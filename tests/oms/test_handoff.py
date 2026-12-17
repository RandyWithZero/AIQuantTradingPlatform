"""Real RISK-03, single-account OMS and SIM-03. Contracts contain inputs only."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest

from backend.data.outbox import digest
from backend.oms.handoff import Account, evidence
from backend.oms.market import Request as Intent
from backend.oms.proof import verify_cut
from backend.risk.dispatch import Lease
from backend.risk.markets.checks import Request
from backend.risk.markets.issuance import Submission
from backend.simulator.markets.evidence import Order, STOCKS
from tests.oms.conftest import connect
from tests.oms.test_stock import Disconnect
from tests.risk_markets.conftest import Scenario, shift


PLANS = Path(__file__).resolve().parents[2] / "contracts/simulator-handoff"
ROLES = dict(T1="RISK", T2="EXECUTOR", CALL="EXECUTOR", H3="LOCAL_SIM")
FULL = {"US-S": 10000, "HK-S": 400000}
PART = {"US-S": 6000, "HK-S": 200000}


class Lab:
    def __init__(self, db, schema, mode):
        self.db, self.schema, self.mode = db, schema, mode
        self.now, self.samples, self.inputs, self.join, self.lease = {}, {}, {}, {}, {}
        self.override = {}
        for route in STOCKS:
            plan = json.loads((PLANS / "stock" / f"{route}.json").read_bytes())
            self.join[route] = json.loads((PLANS / "join" / f"{route}-{mode}.json").read_bytes())
            self.lease[route] = Lease(**plan["lease"])
            body = plan["oms_request"]
            raw = body["quote"].encode()
            req = Intent(route, body["intent_id"], body["key"], body["expires_at"], raw)
            risk = Request(*plan["risk_digest_input"][:-1], raw)
            snap = json.loads(raw)["snapshot"]
            order = Order(req.intent_id, route, raw, snap["qty"], snap["lots"], snap["price_minor"])
            self.inputs[route] = Submission(risk, req, order)
            self.now[req.intent_id] = plan["clock"]
            sample = self.samples[route] = Scenario(route)
            sample.change(history=(raw,))
            sample.mandate(expires_at=req.expires_at)
            sample.position(cash_cents=plan["cash_minor"])
        self.account = Account("journal-1", list(self.inputs.values()), self.now.__getitem__,
                               fault="LOSE_ACK" if mode == "LOST" else None)
        self.account.initialize(db)
        self.source = self.account.source

    def connect(self):
        return connect(self.schema)

    def open(self, route, db=None, worker="worker1"):
        def read(stage, r):
            assert r == route
            ctx = self.samples[r].ctx
            now = self.now[self.join[r]["intent"]]
            session = replace(ctx.session, role=ROLES[stage], operation=stage, principal=worker)
            return replace(ctx, session=session, now=now, **self.override.get(stage, {}))

        return self.account.open(db or self.db, route, read, self.connect)

    def ready(self, route):
        o, req = self.open(route), self.inputs[route].request
        assert [o.intake(req) for _ in range(3)] == ["CREATED", "REPLAY", "REPLAY"]
        assert o.receive(req.intent_id) == o.receive(req.intent_id) == "ACK"
        assert o.install_lease(self.lease[route]) == "INSTALLED"
        return o

    def view(self, route):
        return evidence(self.db)["orders"][route]

    def match(self, route):
        p = self.join[route]
        args = (p["intent"], p["execution_id"], p["qty_delta"], p["price_minor"])
        raw = self.source.match(*args)
        assert raw == self.source.match(*args)
        assert json.loads(raw)["sequence"] == p["sequence"]
        return raw

    def restart(self, route):
        with self.connect() as db:
            o = self.open(route, db)
            result = o.recover()
            assert o.dispatch(self.lease[route]) == "NOT_READY"
            return result

    def race(self, route, *workers):
        barrier = Barrier(len(workers))

        def fire(lease):
            with self.connect() as db:
                o = self.open(route, db, lease.holder)
                barrier.wait(timeout=15)
                return o.dispatch(lease)

        with ThreadPoolExecutor(len(workers)) as pool:
            return sorted(pool.map(fire, workers))

    def once(self, route):
        p = self.join[route]
        ref = p["intent"]
        counts = self.source.counts()[ref]
        assert [counts[k] for k in ("calls", "guards", "submissions", "acceptances")] == [1]*4
        with self.connect() as db:
            view = evidence(db)["orders"][route]
            rows = dict(db.execute("SELECT kind, xmin::text FROM oms_fact WHERE kind LIKE %s",
                                   (route + ":%",)).fetchall())
            for names in [("issuance", "origin", "outbox"), ("receipt", "work"),
                          ("attempt", "consumption")]:
                assert len({rows[route + ":" + k] for k in names}) == 1
        f = view["facts"]
        a = f["attempt"]["one"]
        issued = f["issuance"]["one"]
        assert issued["source"]["instance"] == a["instance"] == self.source.instance_id
        assert f["consumption"]["one"]["consumed_by"] == a["value"]["attempt_id"]
        assert issued["original_hash"] == digest(f["origin"]["one"])
        assert issued["approval"]["amount_minor"] == FULL[route]
        assert issued["hold"]["reservation_id"] == f["work"]["one"]["reservation_id"]
        assert (issued["quote_hash"], issued["request_hash"], issued["approval"]["intent_hash"],
                issued["order_hash"]) == tuple(p[k + "_sha256"] for k in ("quote", "risk", "oms", "order"))
        assert f["call"]["one"]["clearance"]["grant"] == f["guard"]["one"]["grant"]
        assert f["call"]["one"]["ticket"]["attempt"] == a["value"]
        print("ONCE", json.dumps(dict(route=route, counts=counts, transactions=rows,
                                      attempt=a, issuance=issued, state=view["state"]), sort_keys=True))

    def retained(self, route):
        view = self.view(route)
        assert view["state"]["reserved"] == FULL[route] and view["state"]["frozen"]
        assert not {"mapping", "fill", "release", "confirmation"} & view["facts"].keys()


@pytest.fixture
def lab():
    if os.getenv("DATA01_OPS_TEST") != "1":
        pytest.skip("Requires isolated Ops PostgreSQL")
    schema = "pair_" + uuid4().hex
    with connect(schema) as db:
        db.execute(f"CREATE SCHEMA {schema}")
        yield lambda mode="FULL": Lab(db, schema, mode)


@pytest.mark.parametrize("mode", ["FULL", "LOST", "CANCEL"])
def test_pair(lab, mode):
    t = lab(mode)
    s = t.source
    for route in STOCKS:
        t.ready(route)
    for route in STOCKS:
        winner = "UNKNOWN" if mode == "LOST" else "ACCEPTED"
        assert t.race(route, t.lease[route], t.lease[route]) == sorted([winner, "NOT_READY"])
        t.once(route)
    assert asdict(t.account.issuer.counts) == dict(authorizations=2, reservations=2, calls=2, guards=2)
    for route in STOCKS:
        p = t.join[route]
        ref, x = p["intent"], p["execution_id"]
        if mode == "CANCEL":
            s.cancel(ref)
        raw = t.match(route)
        if mode == "LOST":
            assert t.restart(route) == "UNKNOWN"
            t.retained(route)
            s.reconnect(ref)
            assert s.replay(ref, (2, 1, 2)) == (raw, s.replay(ref, (1,))[0], raw)
        proof = s.evidence(ref)
        a = proof["accepted"]
        assert a.position == 7 and json.loads(proof["events"][0])["sequence"] == 1
        assert a.order_id == proof["proof"].grant.digest()
        f = proof["fills"][x]
        for key in ("A", "A", "B"):
            assert t.open(route).notify(dict(event_id=key, report_id=key, fill=f)) == "QUEUED"
        assert "fill" not in t.view(route)["facts"]
        assert t.restart(route) == ("FILLED" if mode == "FULL" else "OPEN")
        view = t.view(route)
        facts, state = view["facts"], view["state"]
        assert facts["mapping"]["one"] == asdict(a)
        assert facts["fill"] == {x: f} and len(facts["delivery"]) == 3
        assert facts["call"]["one"]["ticket"] == a.ticket == f["ticket"]
        assert state["reserved"] == (0 if mode == "FULL" else PART[route])
        key = str(state["watermark"])
        assert facts["source"][key]["events"] == [r.decode() for r in proof["events"]]
        assert facts["confirmation"][key]["manifest"]["ticket"] == a.ticket
        print("H7", json.dumps(view, sort_keys=True))
    assert s.account()["cash"] == ({"USD": 90000, "HKD": 600000} if mode == "FULL"
                                    else {"USD": 96004, "HKD": 800500})
    if mode == "CANCEL":
        for route in reversed(STOCKS):
            s.confirm_cancel(t.join[route]["intent"])
            assert t.restart(route) == "CANCELLED"
            assert t.view(route)["state"]["reserved"] == PART[route]
            if route == "HK-S":
                assert t.account.release(t.db, route) == "RETAINED"
        for route in reversed(STOCKS):
            assert t.account.release(t.db, route) == "RELEASED"
            assert t.account.release(t.db, route) == "REPLAY"
            assert t.restart(route) == "CANCELLED"
            view = t.view(route)
            assert view["state"]["reserved"] == 0 and len(view["facts"]["fill"]) == 1
            assert view["facts"]["release"]["one"]["amount_minor"] == PART[route]
            print("RELEASE", route, view["facts"]["release"])
    snapshot = evidence(t.db)
    snapshot["orders"].clear()
    assert len(evidence(t.db)["orders"]) == 2


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("case", ["direct", "late", "race", "same"])
def test_takeover(lab, route, case):
    t = lab()
    old = t.ready(route)
    lease = t.lease[route]
    current = replace(lease, holder="worker2", epoch=2)
    new = t.open(route, worker="worker2")
    assert new.install_lease(current) == "INSTALLED"
    if case == "late":
        before = t.view(route)
        assert old.dispatch(lease) == "LEASE_INVALID"
        view = t.view(route)
        assert view["state"] == before["state"] and view["state"]["status"] == "READY"
        assert view["facts"]["issuance"] == before["facts"]["issuance"]
        assert not {"attempt", "consumption", "call", "guard", "release"} & view["facts"].keys()
        assert t.source.counts()[t.join[route]["intent"]]["calls"] == 0
    if case in ("race", "same"):
        answers = t.race(route, lease if case == "race" else current, current)
        assert answers in (["ACCEPTED", "NOT_READY"], ["ACCEPTED", "LEASE_INVALID"])
    else:
        assert new.dispatch(current) == "ACCEPTED"
    t.once(route)
    view = t.view(route)
    assert view["facts"]["attempt"]["one"]["value"]["lease"] == asdict(current)
    assert view["state"]["reserved"] == FULL[route] and "release" not in view["facts"]


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("case", ["lost", "late_reconnect", "no_delay", "crash", "in_time", "crash_in_time"])
def test_claimed_deadline(lab, route, case, monkeypatch):
    t = lab("LOST")
    o = t.ready(route)
    s, ref = t.source, t.join[route]["intent"]
    start = t.now[ref]
    observe = o.observe

    def delayed(stage, *args):
        if stage == "CALL" and case != "no_delay":
            t.now[ref] = shift(start, 100)
        return observe(stage, *args)

    o.observe = delayed
    if case.startswith("crash"):
        submit = s.submit

        def crash(*args):
            with pytest.raises(TimeoutError, match="ACK_LOST"):
                submit(*args)
            raise SystemExit(37)

        monkeypatch.setattr(s, "submit", crash)
        with pytest.raises(SystemExit):
            o.dispatch(t.lease[route])
        assert t.view(route)["state"]["status"] == "ATTEMPTED"
    else:
        assert o.dispatch(t.lease[route]) == "UNKNOWN"
    t.match(route)
    for ms in (20000, 29999, 30000, 30099, 30100, 50000):
        t.now[ref] = shift(start, ms)
        if ms == 20000:
            assert o.install_lease(replace(t.lease[route], epoch=2, holder="worker2")) in (
                "UNKNOWN", "INSTALLED")
        if (case == "late_reconnect" and ms == 30000) or (case.endswith("in_time") and ms == 29999):
            s.reconnect(ref)
        result = t.restart(route)
        counts = s.counts()[ref]
        view = t.view(route)
        writes = {k: len(view["facts"].get(k, {})) for k in ("mapping", "fill", "confirmation", "release")}
        print("DEADLINE", json.dumps(dict(route=route, case=case, ms=ms, result=result,
                                          state=view["state"], counts=counts, writes=writes)))
        assert counts["lookups"] == (1 if ms == 20000 else 2)
        assert [counts[k] for k in ("calls", "guards", "acceptances", "submissions", "fills")] == [1]*5
        if case.endswith("in_time") and ms == 29999:
            assert result == "OPEN" and view["state"]["reserved"] == PART[route]
            assert writes == dict(mapping=1, fill=1, confirmation=1, release=0)
            return
        assert result == ("UNKNOWN" if ms < 30000 else "NEEDS_REVIEW")
        assert view["state"]["since"] == start and counts["barriers"] == 0
        t.retained(route)


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("step", ["T1", "RECEIVE", "T2", "CALL"])
def test_commit_reply_lost(lab, route, step):
    t = lab()
    req = t.inputs[route].request
    o = t.open(route)
    uncertain = t.open(route, Disconnect(t.db, 2 if step == "CALL" else 1))
    if step == "T1":
        assert uncertain.intake(req) == "COMMIT_UNKNOWN/PENDING"
        assert o.intake(req) == "REPLAY"
        assert t.account.issuer.counts.reservations == 1
    elif step == "RECEIVE":
        assert o.intake(req) == "CREATED"
        assert uncertain.receive(req.intent_id) == "COMMIT_UNKNOWN/READY"
        assert o.receive(req.intent_id) == "ACK"
    else:
        t.ready(route)
        assert uncertain.dispatch(t.lease[route]) == (
            "COMMIT_UNKNOWN/OPEN" if step == "CALL" else "COMMIT_UNKNOWN/UNKNOWN")
        assert o.dispatch(t.lease[route]) == "NOT_READY"
        if step == "T2":
            t.retained(route)
            assert t.source.counts()[req.intent_id]["calls"] == 0
        else:
            t.once(route)
    assert t.view(route)["state"]["reserved"] == FULL[route]


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("stage", ["T2", "CALL", "H3"])
def test_revoked(lab, route, stage):
    t = lab()
    o = t.ready(route)
    t.override[stage] = {"revoked": True}
    assert o.dispatch(t.lease[route]) == ("RISK_HOLD" if stage == "T2" else "UNKNOWN")
    t.retained(route)
    counts = t.source.counts()[t.join[route]["intent"]]
    assert counts["calls"] == int(stage == "H3") and counts["submissions"] == 0
    assert o.dispatch(t.lease[route]) == "NOT_READY"


@pytest.mark.parametrize("route", STOCKS)
def test_wrong_source_and_missing_pages(lab, route, monkeypatch):
    t = lab("LOST")
    s, ref = t.source, t.join[route]["intent"]
    assert t.ready(route).dispatch(t.lease[route]) == "UNKNOWN"
    t.match(route)
    wrong = Account(s.generation, list(t.inputs.values()), t.now.__getitem__)
    with t.connect() as db:
        o = wrong.open(db, route, lambda *_: pytest.fail("no authority"), t.connect)
        before = wrong.source.counts()
        assert o.recover() == "UNKNOWN" and wrong.source.counts() == before
        t.retained(route)
    s.reconnect(ref)
    query = s.query
    for i in range(7):
        def missing(ref, revision):
            cut = query(ref, revision)
            assert s.complete(ref, cut, revision)
            cut.pages.pop(i)
            cut.manifest["hashes"] = [digest(p) for p in cut.pages]
            return cut

        with monkeypatch.context() as patch:
            patch.setattr(s, "query", missing)
            assert t.restart(route) == "UNKNOWN"
        t.retained(route)
    assert s.counts()[ref]["barriers"] == 7
    t.db.execute("ALTER TABLE oms_fact ADD CONSTRAINT interrupt CHECK(kind NOT LIKE '%:confirmation')")
    with pytest.raises(psycopg.errors.CheckViolation):
        t.open(route).recover()
    t.db.execute("ALTER TABLE oms_fact DROP CONSTRAINT interrupt")
    t.retained(route)
    old = s.head(ref)
    assert t.restart(route) == "OPEN"
    assert t.view(route)["state"]["watermark"] == old.position + 1
    assert len(t.view(route)["facts"]["fill"]) == 1 and s.counts()[ref]["barriers"] == 9


@pytest.mark.parametrize("route", STOCKS)
def test_early_report(lab, route):
    t = lab("LOST")
    o = t.ready(route)
    s, p = t.source, t.join[route]
    ref, x = p["intent"], p["execution_id"]
    assert o.dispatch(t.lease[route]) == "UNKNOWN"
    s.reconnect(ref)
    hint = dict(event_id="E", report_id="R", fill={"execution_id": x})
    assert o.notify(hint) == "QUARANTINE"
    assert "delivery" not in t.view(route)["facts"]
    before = s.query(ref, 20)
    t.match(route)
    after = s.query(ref, 21)
    fill = s.evidence(ref)["fills"][x]
    original = t.view(route)["facts"]["origin"]["one"]
    args = after, original, asdict(s.lookup(ref)), 21, None
    with pytest.raises(ValueError, match="CALLBACK_BEFORE_MATCH"):
        verify_cut(*args, {x: (19, 0, digest(fill))})
    assert verify_cut(*args, {x: (21, before.watermark, digest(fill))})[0] == "OPEN"
    t.retained(route)


@pytest.mark.parametrize("route", STOCKS)
def test_collisions_and_damaged_consumption(lab, route):
    t = lab()
    o = t.ready(route)
    request = t.inputs[route].request
    for field in ("key", "intent_id", "quote"):
        assert o.intake(replace(request, **{field: b"{}" if field == "quote" else "other"})) == "INTENT_CONFLICT"
    assert t.account.issuer.counts.authorizations == 1
    assert o.dispatch(t.lease[route]) == "ACCEPTED"
    t.db.execute("DELETE FROM oms_fact WHERE kind=%s", (route + ":consumption",))
    assert o.recover() == "HISTORY_DAMAGED"
    with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
        evidence(t.db)
    assert t.source.counts()[request.intent_id]["lookups"] == 0


@pytest.mark.parametrize("route", STOCKS)
def test_rollback_after_claim(lab, route):
    t = lab()
    o = t.ready(route)
    t.db.execute("ALTER TABLE oms_fact ADD CONSTRAINT interrupt CHECK(kind NOT LIKE '%:attempt')")
    with pytest.raises(psycopg.errors.CheckViolation):
        o.dispatch(t.lease[route])
    t.db.execute("ALTER TABLE oms_fact DROP CONSTRAINT interrupt")
    # The one-process issuer remembers the proposal. A DB rollback cannot silently re-arm it.
    assert o.dispatch(t.lease[route]) == "RISK_HOLD"
    assert not {"attempt", "consumption", "release"} & t.view(route)["facts"].keys()
    assert t.source.counts()[t.join[route]["intent"]]["calls"] == 0
    t.retained(route)


@pytest.mark.parametrize("first", STOCKS)
def test_single_execution_namespace(lab, first):
    t = lab()
    for route in STOCKS:
        assert t.ready(route).dispatch(t.lease[route]) == "ACCEPTED"
    for route in sorted(STOCKS, key=lambda r: r != first):
        p = t.join[route]
        args = p["intent"], "X1", p["qty_delta"], p["price_minor"]
        if route == first:
            t.source.match(*args)
            assert t.restart(route) == "FILLED"
        else:
            with pytest.raises(ValueError, match="EXECUTION_CONFLICT"):
                t.source.match(*args)
            assert t.restart(route) == "OPEN"
            assert "fill" not in t.view(route)["facts"]
    assert t.db.execute("SELECT identity FROM oms_fact WHERE kind='fill'").fetchall() == [("X1",)]


def test_offline_pages_with_pending_stock_orders(lab, tmp_path):
    from tests.oms.test_index import CONTEXT, offline, read_index

    t = lab()
    t.ready("US-S")
    assert t.ready("HK-S").dispatch(t.lease["HK-S"]) == "ACCEPTED"

    def snapshot():
        return evidence(t.db), t.source.counts(), t.account.issuer.counts, t.account.issuer.audit

    before = snapshot()
    path = tmp_path / "history.db"
    offline.create(path, CONTEXT)
    for route in offline.ROUTES:
        pages = read_index(route=route, context=CONTEXT).pages
        for expected in ("APPENDED", "DUPLICATE", "DUPLICATE"):
            for raw in pages:
                assert offline.append(path, route, CONTEXT, raw) == expected
            assert snapshot() == before
