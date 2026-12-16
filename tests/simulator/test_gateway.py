import json
from dataclasses import replace

import pytest

from backend.simulator.gateway import Gateway


def rows(snapshot, stream):
    return [row for page in snapshot.pages if page["stream"] == stream for row in page["rows"]]


def test_s01_deterministic_full(inputs, gateway, ticket, fill):
    def run(g):
        g.preflight("worker1", ticket)
        receipt = g.submit("worker1", ticket)
        assert receipt.position == 7 and receipt.order_id == "O1"
        match = fill(g, "E1")
        assert fill(g, "E1") == match
        proof = g.query("oms", ticket.ref, 0)
        assert g.complete("oms", ticket.ref, proof, 0)
        assert rows(proof, "positions") == [["SYNTH", 10]]
        assert rows(proof, "balances") == [["USD", "900.00"]]
        assert rows(proof, "orders")[0]["status"] == "FILLED"
        assert len(rows(proof, "fills")) == 1
        assert g.counters("oms") == dict(C=1, S=1, calls=("ACCEPTED",))
        return g.replay("oms", ticket.ref), proof

    assert run(gateway) == run(Gateway(**inputs))


def test_s02_extra_call_is_visible(opened, ticket, fill):
    original = opened.lookup("oms", ticket.ref)
    assert opened.submit("worker1", ticket) == original
    cb = fill(opened, "E1")
    assert opened.replay("oms", ticket.ref, (2, 2, 2)) == (cb,) * 3
    assert opened.counters("oms") == dict(C=2, S=1, calls=("ACCEPTED", "REPLAY"))
    with pytest.raises(ValueError, match="ALREADY_ACCEPTED"):
        opened.seal("recover", ticket)


def test_s07_lost_ack_partial_and_late_delivery(inputs, ticket, fill):
    g = Gateway(**inputs, fault="LOSE_ACK")
    with pytest.raises(TimeoutError, match="ACK_LOST"):
        g.submit("worker1", ticket)
    with pytest.raises(ConnectionError):
        g.query("oms", ticket.ref, 1)
    late = fill(g, "E1")
    g.refresh("venue", inputs["local"], replace(inputs["review"], risk_version=2, revoked=True))
    result = g.lookup("oms", ticket.ref)
    assert result.state == "ACCEPTED" and result.ref == ticket.ref
    partial = g.query("oms", ticket.ref, 1, omit_page=2)
    assert not g.complete("oms", ticket.ref, partial, 1)
    whole = g.query("oms", ticket.ref, 1)
    assert g.complete("oms", ticket.ref, whole, 1)
    assert g.complete("oms", ticket.ref, whole, 1)
    assert len(rows(whole, "fills")) == 1 and rows(whole, "fills")[0]["position"] == late.position
    assert g.replay("oms", ticket.ref, (2,)) == (late,)
    assert result.response == g.replay("oms", ticket.ref, (1,))[0]
    assert g.counters("oms") == dict(C=1, S=1, calls=("ACK_LOST",))


@pytest.mark.parametrize("tamper", ["manifest", "page", "log", "binding", "cursor", "empty"])
def test_s08_changed_packet_does_not_rebind_original(opened, ticket, tamper):
    ref = ticket.ref
    original = opened.lookup("oms", ref)
    proof = opened.query("oms", ref, 1)
    if tamper == "manifest":
        proof.manifest["prefix"] = "wrong"
    elif tamper == "page":
        proof.pages[-2]["rows"][0][1] = "0.00"
    elif tamper == "binding":
        rows(proof, "outcomes")[0]["binding"]["order_hash"] = "other"
    elif tamper == "cursor":
        proof.pages[0]["next"] = 1
    elif tamper == "log":
        proof.records[0]["position"] = True
    else:
        proof.pages.pop()
    assert not opened.complete("oms", ref, proof, 1)
    fresh = opened.query("oms", ref, 1)
    assert opened.complete("oms", ref, fresh, 1)
    assert not opened.complete("oms", "J", fresh, 1)
    assert not opened.complete("oms", ref, fresh, 2)
    assert opened.lookup("oms", ref) == original


def test_s11_s12_out_of_order_reports(opened, ticket, fill):
    ref = ticket.ref
    p1 = fill(opened, "P1")
    first = opened.query("oms", ref, 0)
    assert rows(first, "balances") == [["USD", "960.00"]]
    p2 = fill(opened, "P2")
    assert opened.replay("oms", ref, (2, 2, 4, 4, 2)) == (p1, p1, p2, p2, p1)
    events = opened.replay("oms", ref, (4, 1, 2, 5, 3))
    payloads = [opened.verify_callback("oms", ref, cb)["payload"] for cb in events]
    assert [p.get("status", p.get("qty_delta")) for p in payloads] == ["6", "ACK", "4", "FILLED", "PARTIAL"]
    last = opened.query("oms", ref, 1)
    assert last.records[:first.watermark] == first.records
    assert not opened.complete("oms", ref, first, 0)
    assert last.manifest["counts"]["fills"] == (2, 2)
    assert rows(last, "orders")[0]["status"] == "FILLED"
    assert rows(last, "balances") == [["USD", "900.00"]]
    with pytest.raises(ValueError, match="REVISION_REGRESSED"):
        opened.query("oms", ref, 0)
    assert opened.complete("oms", ref, last, 1)


def test_s13_business_rejection(inputs, ticket):
    g = Gateway(**inputs, fault="REJECT")
    response = g.submit("worker1", ticket)
    assert response.state == "ACCEPTED" and g.counters("oms")["S"] == 1
    assert g.replay("oms", ticket.ref, (1, 1)) == (response.response,) * 2
    assert json.loads(response.response.raw)["payload"]["reason_code"] == "SIM_REJECT"
    for _ in range(2):
        proof = g.query("oms", ticket.ref, 0)
        assert g.complete("oms", ticket.ref, proof, 0)
        assert rows(proof, "orders")[0]["status"] == "REJECTED"
        assert rows(proof, "fills") == [] and rows(proof, "balances") == [["USD", "1000.00"]]


def test_s14_timeouts_do_not_change_acceptance(inputs, opened, ticket):
    for now in (0, 29999, 30000):
        opened.refresh("venue", inputs["local"], replace(inputs["review"], now=now, frozen=True))
        with pytest.raises(TimeoutError):
            opened.query("oms", ticket.ref, 1, timeout=True)
        assert opened.lookup("oms", ticket.ref).state == "ACCEPTED"
        assert opened.counters("oms") == dict(C=1, S=1, calls=("ACCEPTED",))


def test_s14_gap_then_new_proof(inputs, ticket):
    ref = ticket.ref
    g = Gateway(**inputs, fault="BEFORE_ACCEPT")
    with pytest.raises(TimeoutError, match="UNKNOWN"):
        g.submit("worker1", ticket)
    assert g.query("oms", ref, 0) is None
    assert not g.complete("oms", ref, None, 0)
    sealed = g.seal("recover", ticket)
    assert sealed.position == 2 and sealed == g.seal("recover", ticket)
    gap = g.query("oms", ref, 1, omit_position=1)
    assert [row["position"] for row in gap.records] == [2, 3]
    assert gap.watermark == 0 and not g.complete("oms", ref, gap, 1)
    assert g.counters("oms") == dict(C=1, S=0, calls=("UNKNOWN",))
    whole = g.reread("oms", ref, 3)
    assert whole.watermark == 3 and g.complete("oms", ref, whole, 1)
    assert not g.complete("oms", ref, gap, 1)
    assert rows(whole, "outcomes")[0]["state"] == "SEALED_UNACCEPTED"
    assert not rows(whole, "orders") and not rows(whole, "fills")
    for _ in range(2):
        with pytest.raises(ValueError, match="SEALED_UNACCEPTED"):
            g.submit("worker1", ticket)
    assert g.counters("oms")["S"] == 0


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "FILLED"])
def test_s24_cancel_race(inputs, opened, ticket, fill, status):
    ref = ticket.ref
    fill(opened, "P1")
    opened.refresh("venue", inputs["local"], replace(inputs["review"], stopped=True))
    assert opened.cancel("oms", ref) == opened.cancel("oms", ref) == "CANCEL_PENDING"
    if status == "FILLED":
        fill(opened, "P2")
        assert opened.finish("venue", ref, "CANCELLED") == "FILLED"
        late = opened.replay("oms", ref, (4, 3))
        assert [json.loads(e.raw)["payload"]["status"] for e in late] == ["CANCEL_PENDING", "PARTIAL"]
    else:
        assert opened.finish("venue", ref, status) == status
        with pytest.raises(ValueError):
            fill(opened, "P2")
    proof = opened.query("oms", ref, 1)
    order = rows(proof, "orders")[0]
    assert opened.cancel("oms", ref) == order["status"] == status
    assert max(item["position"] for item in rows(proof, "fills")) < order["status_at"]
    assert order["leaves"] == (0 if status == "FILLED" else 6)


@pytest.mark.parametrize("change", [
    {"account_id": "B"}, {"environment": "LIVE"}, {"schema_version": "2.0.0"},
    {"causation_id": "00000000-0000-4000-8000-000000000002"}, {"source": "OTHER"},
    {"client_order_ref": "00000000-0000-4000-8000-000000000012"}, {"fee": "0.01"},
    {"qty_delta": "1"}, {"price": "9.99"}, {"currency": "HKD"},
])
def test_misbound_callback(opened, ticket, fill, change):
    cb = fill(opened, "E1")
    data = json.loads(cb.raw)
    (data if next(iter(change)) in data else data["payload"]).update(change)
    damaged = replace(cb, raw=json.dumps(data, sort_keys=True, separators=(",", ":")).encode())
    with pytest.raises(ValueError):
        opened.verify_callback("oms", ticket.ref, damaged)
    assert opened.verify_callback("oms", ticket.ref, cb)["payload"]["execution_id"] == "qa-e1"


@pytest.mark.parametrize("x,qty,price", [
    ("other", 7, "10.00"), ("other", True, "10.00"), ("other", 1, "10.01"),
    ("other", 1, "9.999"), ("other", 1, "0.00"), ("", 1, "9.99"), ("qa-p1", 4, "9.99"),
])
def test_invalid_match_is_atomic(opened, ticket, fill, x, qty, price):
    fill(opened, "P1")
    before = opened.replay("oms", ticket.ref)
    with pytest.raises(ValueError):
        opened.match("venue", ticket.ref, x, qty, price)
    assert opened.replay("oms", ticket.ref) == before
    proof = opened.query("oms", ticket.ref, 1)
    assert len(rows(proof, "fills")) == 1


def test_proof_manifest_against_raw_log_and_pages(opened, ticket):
    from backend.core.contracts import digest

    ref = ticket.ref
    opened.match("venue", ref, "X1", 4, "9.99")
    snapshot = opened.query("oms", ref, 0)
    m = snapshot.manifest
    assert m["barrier"] == m["watermark"] == snapshot.watermark == 9
    assert m["prefix"] == digest(snapshot.records)
    assert m["hashes"] == list(map(digest, snapshot.pages))
    assert set(m["counts"]) == {"outcomes", "orders", "fills", "corrections",
                                "balances", "positions", "unsettled"}
    assert all(v == ("journal-1", 9) for v in m["applied"].values())
    assert rows(snapshot, "balances") == [["USD", "960.04"]]
    assert rows(snapshot, "fills") == [snapshot.records[7]["content"]]
    assert snapshot.records[8]["kind"] == "BARRIER"
    opened.match("venue", ref, "X2", 6, "10.00")
    assert opened.reread("oms", ref, 9) == snapshot
    assert not opened.complete("oms", ref, snapshot, 0)
    assert rows(opened.query("oms", ref, 1), "balances") == [["USD", "900.04"]]


def test_bad_callback_reference(opened, ticket, fill):
    cb = fill(opened, "P1")
    with pytest.raises(ValueError, match="UNBOUND_CALLBACK"):
        opened.verify_callback("oms", ticket.ref, replace(cb, callback_id="foreign"))
    with pytest.raises(ValueError, match="NO_ORDER"):
        opened.replay("oms", "J")
    assert opened.lookup("oms", "J") is None
