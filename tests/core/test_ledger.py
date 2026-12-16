import json
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from itertools import permutations

import pytest

from backend.core.contracts import SCOPE, SOURCE
from backend.core.ledger import HistoryError, Ledger


def send(ledger, event, source=SOURCE):
    return ledger.consume(json.dumps(event).encode(), source=source, callback_id="callback-1")


def changed(event, **kwargs):
    return dict(event, payload={**event["payload"], **kwargs})


def alias(event, n):
    report_id = f"00000000-0000-4000-8000-{1000+n:012d}"
    event_id = f"00000000-0000-4000-8000-{2000+n:012d}"
    return dict(changed(event, report_id=report_id, source_sequence=str(n)), event_id=event_id)


def balances(ledger):
    view = ledger.account()
    assert view["cash"]["HKD"] == "12.34"
    assert view["fx_as_of"] is view["total_value"] is None
    assert view["position"]["qty_unit"] == "SHARE"
    return (view["cash"]["USD"], view["position"]["qty"], view["reserved_usd"],
            view["batch_count"])


@pytest.mark.parametrize("order", sorted(set(permutations([0, 0, 0, 1, 1]))))
def test_replays(ledger, chain, order):
    assert send(ledger, chain[3]) == "STATUS"
    results = [send(ledger, chain[4 + index]) for index in order]
    assert results.count("BOOKED") == 2
    assert results.count("DUPLICATE") == 3
    assert balances(ledger) == ("900.00", "10", "0.00", 2)
    assert ledger.account()["status"] == "FILLED"
    rows = ledger.audit()
    assert len(rows) == 6
    batches = [row["batch"] for row in rows if row["batch"]]
    assert sum(b["shares"] for b in batches) == 10
    assert all(b["cash_credit"] == b["securities_debit"] for b in batches)


def test_price_improvement_and_snapshot(ledger, chain):
    assert send(ledger, changed(chain[4], price="8.75")) == "BOOKED"
    assert balances(ledger) == ("965.00", "4", "60.00", 1)
    assert ledger.account()["available_usd"] == "905.00"
    assert ledger.reconcile(scope=SCOPE, source=SOURCE, cash={"USD": "965.00", "HKD": "12.34"},
                            shares="4", reserved_usd="60.00")
    assert send(ledger, changed(chain[5], price="8.99")) == "BOOKED"
    assert balances(ledger) == ("911.06", "10", "0.00", 2)


@pytest.mark.parametrize("override", [
    {"cash": {"USD": "959.99", "HKD": "12.34"}}, {"cash": {"USD": "960.00"}},
    {"shares": "5"}, {"reserved_usd": "0.00"},
])
def test_discrepancy_stops_account(ledger, chain, override):
    send(ledger, chain[4])
    snapshot = dict(scope=SCOPE, source=SOURCE, cash={"USD": "960.00", "HKD": "12.34"},
                    shares="4", reserved_usd="60.00")
    assert not ledger.reconcile(**{**snapshot, **override})
    assert not ledger.reconcile(**snapshot)
    with pytest.raises(HistoryError):
        send(ledger, chain[5])
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


def test_concurrent_delivery(ledger, chain):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda n: send(ledger, alias(chain[4], n)), range(1, 17)))
    assert results.count("BOOKED") == 1 and results.count("DUPLICATE") == 15
    assert balances(ledger) == ("960.00", "4", "60.00", 1)
    assert len(ledger.audit()) == 16


def test_audit_failure_preserves_fifo_and_replay(ledger, chain, monkeypatch):
    def fail(receipt):
        assert receipt.batch.shares == 4
        raise OSError("interrupted before commit")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_commit", fail)
        with pytest.raises(OSError):
            send(ledger, chain[4])
        assert not ledger.audit()
        assert balances(ledger) == ("1000.00", "0", "100.00", 0)
        assert ledger.account()["hold"]
    assert ledger.recover() == ["BOOKED"]
    assert ledger.recover() == []
    for _ in range(2):
        assert send(ledger, chain[4]) == "DUPLICATE"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


@pytest.mark.parametrize("field", ["batch", "audit"])
def test_missing_history(ledger, chain, field):
    send(ledger, chain[4])
    ledger._journal = (replace(ledger._journal[0], **{field: None}),)
    with pytest.raises(HistoryError):
        send(ledger, chain[5])
    with pytest.raises(HistoryError):
        ledger.account()
    assert len(ledger._inbox) - len(ledger._journal) == 1


@pytest.mark.parametrize("field,value", [
    ("mapped_ref", ""), ("intent_hash", "a" * 64), ("consumed_by", "other"),
    ("scope", ("LIVE", "A")), ("scope", ("SIMULATOR", "B")), ("epoch", True),
    ("authorization_id", "other"), ("reservation_id", "other"), ("decision_hash", ""),
    ("source", "other"), ("reserved_amount", "99.99"),
])
def test_requires_independent_accepted_binding(setup_order, field, value):
    setup_order["accepted"] = replace(setup_order["accepted"], **{field: value})
    with pytest.raises(ValueError):
        Ledger(**setup_order)


@pytest.mark.parametrize("override", [
    {"live_enabled": True}, {"allow_options": True}, {"live_enabled": 0},
    {"cash": {"USD": "99.99"}}, {"cash": {"USD": "100.001"}},
    {"cash": {"HKD": "1000.00"}}, {"cash": {"USD": "1000000000000000000.00"}},
])
def test_configuration(setup_order, override):
    with pytest.raises(ValueError):
        Ledger(**{**setup_order, **override})


@pytest.mark.parametrize("field,value", [
    ("environment", "PAPER"), ("environment", "LIVE"), ("account_id", "B"),
    ("causation_id", "00000000-0000-4000-8000-000000000888"),
    ("correlation_id", "00000000-0000-4000-8000-000000000888"),
    ("event_id", "00000000-0000-4000-8000-000000000001"),
    ("schema_version", "1.0.1"), ("occurred_at", "2026-02-30T00:00:00.000Z"),
    ("recorded_at", "2026-01-05T14:29:59.000Z"),
])
def test_unbound_envelope(ledger, chain, field, value):
    assert send(ledger, dict(chain[4], **{field: value})) == "QUARANTINE"
    assert not ledger.audit()
    assert send(ledger, chain[4]) == "BOOKED"


@pytest.mark.parametrize("patch", [
    {"price": 10.0}, {"price": "10.001"}, {"fee": "0.01"}, {"currency": "HKD"},
    {"qty_unit": "CONTRACT"}, {"qty_delta": "0"}, {"qty_delta": "1.5"},
    {"security_type": "OPTION"}, {"qty_cumulative": "4"}, {"side": "SELL"},
    {"source": "UNKNOWN"}, {"execution_id": ""}, {"source_sequence": "01"},
    {"client_order_ref": "00000000-0000-4000-8000-000000000888"},
])
def test_invalid_payload(ledger, chain, patch):
    assert send(ledger, changed(chain[4], **patch)) == "QUARANTINE"
    assert balances(ledger) == ("1000.00", "0", "100.00", 0)
    assert not ledger.audit()


def test_reject_duplicate_keys_and_unknown_transport(ledger, chain):
    raw = json.dumps(chain[4]).replace('"price":', '"price": "9.99", "price":')
    assert ledger.consume(raw.encode(), source=SOURCE, callback_id="a") == "QUARANTINE"
    assert send(ledger, chain[4]["payload"]) == "QUARANTINE"
    assert send(ledger, chain[4], source="other") == "QUARANTINE"
    assert len(ledger._quarantine) == 3
    assert not ledger.audit()


@pytest.mark.parametrize("key", ["event_id", "report_id"])
def test_duplicate_alias_cannot_be_reassigned(ledger, chain, key):
    send(ledger, chain[4])
    dup = alias(chain[4], 7)
    assert send(ledger, dup) == "DUPLICATE"
    other = chain[5]
    if key == "event_id":
        other = dict(other, event_id=dup[key])
    else:
        other = changed(other, report_id=dup["payload"][key])
    assert send(ledger, other) == "ALIAS_CONFLICT"
    assert send(ledger, chain[5]) == "QUARANTINE"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


def test_disputed_price_blocks_new_fill(ledger, chain):
    send(ledger, chain[4])
    assert send(ledger, changed(alias(chain[4], 9), price="9.99")) == "EXECUTION_CONFLICT"
    assert send(ledger, chain[4]) == "DUPLICATE"
    assert send(ledger, chain[5]) == "QUARANTINE"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


@pytest.mark.parametrize("patch", [{"price": "10.01"}, {"qty_delta": "7"}])
def test_order_limit(ledger, chain, patch):
    send(ledger, chain[4])
    assert send(ledger, changed(chain[5], **patch)) == "LIMIT_EXCEEDED"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


def test_correction_review_only(ledger, chain, correction):
    send(ledger, chain[4])
    assert send(ledger, correction) == "NEEDS_REVIEW"
    assert send(ledger, alias(correction, 3)) == "DUPLICATE"
    assert send(ledger, changed(alias(correction, 4), reason_code="OTHER")) == "CORRECTION_CONFLICT"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


@pytest.mark.parametrize("status", ["CANCELLED", "EXPIRED", "FILLED"])
def test_status_never_releases(ledger, chain, status):
    send(ledger, chain[4])
    assert send(ledger, changed(chain[3], status=status)) == "STATUS"
    assert ledger.account()["hold"] == "RECONCILE_REQUIRED"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


def test_late_fill_after_cancel_pending(ledger, chain):
    send(ledger, changed(chain[3], status="CANCEL_PENDING", source_sequence="50"))
    assert send(ledger, chain[4]) == "BOOKED"
    assert ledger.account()["status"] == "CANCEL_PENDING"
    send(ledger, chain[5])
    assert ledger.account()["status"] == "FILLED"


def test_qa_e1_disconnect_and_replay(ledger, chain):
    # Project the QA DSL onto the v1 envelope. Only the ledger oracle is in scope.
    root = Path(__file__).resolve().parents[1]
    qa = json.loads((root / "acceptance/simulator/synthetic-inputs.json").read_bytes())
    fill = qa["executions"]["E1"]
    event = changed(chain[4], execution_id=fill["execution_id"], qty_delta=fill["quantity_delta"],
                    price=fill["price"], fee=fill["fee"])
    assert send(ledger, event) == "BOOKED"
    assert ledger.recover() == []
    assert [send(ledger, event) for _ in range(2)] == ["DUPLICATE", "DUPLICATE"]
    expected = qa["oracles"]["filled_once"]
    assert balances(ledger) == (expected["cash"], expected["position"], expected["reserved"],
                                expected["ledger_business_events"])
    assert [row["received_sequence"] for row in ledger.audit()] == [1, 2, 3]


def test_recovery_never_rebinds_pending_input(ledger, chain, monkeypatch):
    def interrupt(receipt):
        raise OSError("interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(ledger, "_commit", interrupt)
        with pytest.raises(OSError):
            send(ledger, chain[4])
    ledger._inbox[0] = replace(ledger._inbox[0], raw=json.dumps(chain[5]).encode())
    with pytest.raises(HistoryError):
        ledger.recover()
    assert not ledger.audit()


def test_snapshot_is_scoped(ledger):
    with pytest.raises(ValueError, match="FORBIDDEN"):
        ledger.reconcile(scope=("SIMULATOR", "B"), source=SOURCE, cash={}, shares="0",
                         reserved_usd="0.00")
    assert not ledger.audit() and ledger.account()["hold"] is None


def test_immutable_caller_views(ledger, chain):
    send(ledger, chain[4])
    ledger.audit()[0]["batch"]["shares"] = 999
    ledger.account()["cash"].clear()
    assert balances(ledger) == ("960.00", "4", "60.00", 1)
    assert ledger.audit()[0]["batch"]["shares"] == 4


def test_status_key_conflict_blocks_new_fill(ledger, chain):
    send(ledger, chain[4])
    status = changed(chain[3], report_id=chain[4]["payload"]["report_id"])
    assert send(ledger, status) == "ALIAS_CONFLICT"
    assert send(ledger, chain[5]) == "QUARANTINE"
    assert balances(ledger) == ("960.00", "4", "60.00", 1)


def test_truncated_journal_is_not_pending_work(ledger, chain):
    send(ledger, chain[4])
    ledger._journal = ()
    with pytest.raises(HistoryError):
        ledger.recover()
    assert ledger._journal == ()
