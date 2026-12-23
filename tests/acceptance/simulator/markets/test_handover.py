"""Compare committed SIM-03 records to the pre-match inputs and independent cash plan."""
import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from backend.core.markets.booking import Booking
from tests.core_markets.conftest import ACCESS
from tests.core_markets.test_booking import delivery, snapshot

from .plan import STOCKS, frozen, quote, rows, wire


def digest(obj):
    return sha256(wire(obj)).hexdigest()


def log(t, route, step, **data):
    print("CHAIN", t.join[route]["scenario"], step, json.dumps(data, sort_keys=True))


def point(t, book, route, step):
    case = t.join[route]["scenario"]
    [plan] = [r for r in rows("balances") if (r["id"], r["point"]) == (case, step)]
    c = plan["ccy"]
    with t.connect() as db:
        v = book.observe(db)
        cash, held = db.execute("SELECT cash,held FROM booking_funds WHERE currency=%s", (c,)).fetchone()
        shares, = db.execute("SELECT qty FROM booking_position WHERE route=%s", (route,)).fetchone()
        debit, credit, batches = db.execute(
            "SELECT coalesce(sum(debit),0),coalesce(sum(credit),0),count(*) "
            "FROM booking_entry WHERE currency=%s", (c,)).fetchone()
    actual = dict(cumulative_debit=int(debit), cash=cash, shares=shares, held=held,
                  available=cash-held, booked_batches=batches, cumulative_cancel_release=v["released"].get(route, 0))
    log(t, route, step, actual=actual, balances=v["balances"], writes=v["writes"])
    assert not v["frozen"] and debit == credit
    assert actual == {k: int(plan[k]) for k in actual}
    b = v["balances"]
    assert (b["cash"][c], b["reserved"][c], b["available"][c], b["shares"][route]) == (
        cash, held, cash-held, shares)
    assert b["total_value"] is b["fx_as_of"] is None


def submit(t):
    for r in STOCKS:
        p = frozen(r, t.mode)
        assert t.join[r] == p
        req = t.inputs[r].request
        assert req.quote == quote("Q-" + r)
        snap = json.loads(req.quote)["snapshot"]
        assert snap["trace_id"] == p["trace"] and set(snap["stages"].values()) == {p["market_ref"]}
        o = t.open(r)
        results = [o.intake(req) for _ in range(3)]
        assert results == ["CREATED", "REPLAY", "REPLAY"]
        assert [o.receive(req.intent_id) for _ in range(2)] == ["ACK", "ACK"]
        assert o.install_lease(t.lease[r]) == "INSTALLED"
        log(t, r, "INTAKE", results=results, state=t.view(r)["state"])
    book = Booking(replace(ACCESS, verified_snapshot=True), t.account, t.connect)
    book.initialize(t.db)
    for r in STOCKS:
        point(t, book, r, "T1")
    for r in STOCKS:
        result = t.race(r, t.lease[r], t.lease[r])
        assert result == sorted(["NOT_READY", "UNKNOWN" if t.mode == "LOST" else "ACCEPTED"])
        t.once(r)  # Also checks PostgreSQL transaction IDs at all three boundaries.
        facts = t.view(r)["facts"]
        issued = facts["issuance"]["one"]
        p = frozen(r, t.mode)
        assert issued["original_hash"] == digest(facts["origin"]["one"])
        assert [issued["quote_hash"], issued["request_hash"], issued["approval"]["intent_hash"],
                issued["order_hash"]] == [p[k + "_sha256"] for k in ("quote", "risk", "oms", "order")]
        log(t, r, "RACE", result=result, facts=facts)
        point(t, book, r, "T2")
    assert asdict(t.account.issuer.counts) == dict(authorizations=2, reservations=2, calls=2, guards=2)
    return book


def reconcile(t, route):
    p = frozen(route, t.mode)
    ref, x = p["intent"], p["execution_id"]
    s = t.source
    if t.mode == "CANCEL":
        s.cancel(ref)
    raw = t.match(route)
    if t.mode == "LOST":
        assert t.restart(route) == "UNKNOWN"
        t.retained(route)
        s.reconnect(ref)
        replay = s.replay(ref, (2, 1, 2))
        assert replay == (raw, s.replay(ref, (1,))[0], raw)
        log(t, route, "RECONNECT", events=[r.decode() for r in replay], state=t.view(route)["state"])
    e = s.evidence(ref)
    assert e["lost_ack"] == (t.mode == "LOST")
    a, fill = e["accepted"], e["fills"][x]
    assert (a.position, fill["position"]) == (7, 8)
    assert (fill["qty_delta"], fill["price_minor"], fill["fee_minor"]) == (p["qty_delta"], p["price_minor"], 0)
    assert json.loads(e["events"][0])["sequence"] == 1
    assert json.loads(raw)["execution_id"] == x
    for k in ("a", "a", "b"):
        assert t.open(route).notify(dict(event_id="E"+k, report_id="M"+k, fill=fill)) == "QUEUED"
    assert "fill" not in t.view(route)["facts"]
    before = s.head(ref)
    assert t.restart(route) == ("FILLED" if t.mode == "FULL" else "OPEN")
    after = s.head(ref)
    v = t.view(route)
    f, key = v["facts"], str(v["state"]["watermark"])
    cut, src = f["confirmation"][key], f["source"][key]
    log(t, route, "H7", view=v, counts=s.counts()[ref])
    assert src["before"] == asdict(before) and src["after"] == asdict(after)
    assert after.position == before.position + 1
    assert digest(cut["records"][:-1]) == before.prefix and digest(cut["records"]) == after.prefix
    assert src["events"] == [event.decode() for event in e["events"]]
    assert f["mapping"]["one"] == asdict(a) and f["fill"] == {x: fill}
    assert a.order_id == digest(f["guard"]["one"]["grant"])
    assert f["call"]["one"]["ticket"] == a.ticket == fill["ticket"] == cut["manifest"]["ticket"]
    pages = cut["pages"]
    assert [q["stream"] for q in pages] == [
        "outcomes", "orders", "fills", "corrections", "positions", "balances", "unsettled"]
    assert all(q["next"] is None and q["index"] == 0 for q in pages)
    assert pages[0]["rows"] == [asdict(a)] and pages[2]["rows"] == [fill]
    assert list(map(digest, pages)) == cut["manifest"]["hashes"]
    return delivery(t, route, raw)


def apply_one(t, book, item, code):
    route = item["route"]
    n = book.receive(t.db, **item)
    with t.connect() as db:
        before = book.observe(db)
        assert before["applied"] == n - 1 and before["received"] == n
        assert before["inbox"][-1][-2:] == (item.get("acceptance"), item["raw"])
        assert book.recover(db) == code
        v = book.observe(db)
        receipt = v["audit"][n]
        log(t, route, "T4", receipt=receipt, raw=item["raw"].decode(), writes=v["writes"],
            delivery=[x.decode() if isinstance(x, bytes) else x for x in before["inbox"][-1]])
        assert v["applied"] == n and receipt["code"] == code
        assert receipt["before"] == before["balances"] and receipt["after"] == v["balances"]
        assert db.execute("SELECT a.xmin=c.xmin FROM booking_audit a JOIN booking_control c "
                          "ON c.applied=a.n WHERE a.n=%s", (n,)).fetchone() == (True,)
        if code == "BOOKED":
            assert db.execute("SELECT e.execution_id,e.xmin=a.xmin AND e.xmin=p.xmin AND e.xmin=f.xmin "
                              "FROM booking_entry e JOIN booking_audit a USING(n) "
                              "JOIN booking_funds f USING(currency) JOIN booking_position p ON p.route=%s "
                              "WHERE n=%s", (route, n)).fetchone() == (t.join[route]["execution_id"], True)
        elif code != "RELEASE":
            assert before["balances"] == v["balances"]
            assert before["fills"] == v["fills"] and before["released"] == v["released"]
    return v


@pytest.mark.parametrize("mode", ["FULL", "LOST", "CANCEL"])
def test_handover(lab, mode):
    t = lab(mode)
    book = submit(t)
    for r in STOCKS:
        item = reconcile(t, r)
        apply_one(t, book, item, "BOOKED")
        for copy in (item, delivery(t, r, item["raw"], "alias")):
            apply_one(t, book, copy, "DUPLICATE")
        if mode == "LOST":
            ack, = t.source.replay(t.join[r]["intent"], (1,))
            apply_one(t, book, delivery(t, r, ack, "late"), "STATUS")
        point(t, book, r, "BOOKED")
    if mode == "CANCEL":
        for r in reversed(STOCKS):
            raw = t.source.confirm_cancel(t.join[r]["intent"])
            assert t.restart(r) == "CANCELLED"
            apply_one(t, book, delivery(t, r, raw, "terminal"), "STATUS")
            point(t, book, r, "STATUS")
            if r == "HK-S":
                assert t.account.release(t.db, r) == "RETAINED"
        for r in reversed(STOCKS):
            assert t.account.release(t.db, r) == "RELEASED"
            assert t.restart(r) == "CANCELLED"
            cut = snapshot(t, r)
            for code in ("RELEASE", "SNAPSHOT_REPLAY"):
                apply_one(t, book, cut, code)
                point(t, book, r, code)
    else:
        apply_one(t, book, snapshot(t, "US-S"), "MATCH")
    assert book.recover(t.db) == "IDLE"
    v = book.observe(t.db)
    assert v["writes"]["post"] == v["writes"]["entry"] == len(v["fills"]) == 2
    assert v["writes"]["release_call"] == v["writes"]["release"] == (2 if mode == "CANCEL" else 0)
    for r in STOCKS:
        counts = t.source.counts()[t.join[r]["intent"]]
        log(t, r, "FINAL", counts=counts, balances=v["balances"], writes=v["writes"])
        assert all(counts[k] == 1 for k in ("calls", "guards", "submissions", "acceptances", "fills"))


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("stage", ["T1", "CALL"])
@pytest.mark.parametrize("fault", ["OFFTICK", "bad-qty", "currency", "REVOKE"])
def test_handover_denial(lab, route, stage, fault):
    t = lab()
    key = route + "-" + fault
    if fault == "REVOKE":
        t.override[stage] = dict(revoked=True)
        reason = "AUTH_EXPIRED"
    else:
        t.override[stage] = dict(history=(quote(key),))
        [vector] = [v for v in rows("quotes", route) if v["id"] == key]
        reason = vector["expected"]
    if stage == "T1":
        o = t.open(route)
        outcome = o.intake(t.inputs[route].request)
    else:
        o = t.ready(route)
        outcome = o.dispatch(t.lease[route])
    view = t.view(route)
    counts = t.source.counts()[t.join[route]["intent"]]
    audit = asdict(t.account.issuer.audit[-1])
    print("DENY", key, stage, json.dumps(dict(outcome=outcome, audit=audit, counts=counts, state=view["state"])))
    assert audit["primary"] == reason and outcome == (reason if stage == "T1" else "UNKNOWN")
    assert not any(counts[k] for k in ("calls", "submissions", "acceptances", "fills"))
    assert not {"mapping", "confirmation", "fill", "release"} & view["facts"].keys()
    if stage == "CALL":
        assert view["state"]["frozen"] and view["state"]["reserved"] == (10000 if route == "US-S" else 400000)
        assert o.dispatch(t.lease[route]) == "NOT_READY"
    else:
        assert not {"issuance", "work", "attempt", "consumption"} & view["facts"].keys()
        assert not t.account.issuer.reservations
