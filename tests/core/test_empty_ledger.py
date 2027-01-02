"""S20.4 through Ledger.consume. All identities and reports are synthetic."""
import json
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import UUID

import pytest

from backend.core.contracts import SCOPE, SOURCE, decode
from backend.core.ledger import EmptyIntake, HistoryError, Ledger, _Book, _Delivery


@pytest.fixture
def reports(chain):
    path = Path(__file__).resolve().parents[1] / "acceptance/simulator/synthetic-inputs.json"
    qa = json.loads(path.read_bytes())
    case, = (item for item in qa["scenarios"] if item["id"] == "S20")
    assert case["variants"][3] == {"execution_environment": "LIVE"}
    fill = qa["executions"]["E1"]
    assert fill["order_alias"] == case["input"] == "I"
    event = chain[4]
    payload = dict(event["payload"], execution_id=fill["execution_id"],
                   qty_delta=fill["quantity_delta"], price=fill["price"], fee=fill["fee"])
    control = dict(event, payload=payload)
    foreign = dict(control, environment=case["variants"][3]["execution_environment"])
    raw, other = (json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
                  for obj in (control, foreign))
    assert decode(raw, "ExecutionReport")["environment"] == "SIMULATOR"
    assert other == raw.replace(b'"environment":"SIMULATOR"', b'"environment":"LIVE"', 1)
    return raw, other


def intake(chain, raw):
    return EmptyIntake(
        pin=("db", "schema", "run", *SCOPE, SOURCE, "sim", "generation"),
        ref=chain[1]["payload"]["intent_id"], caller_id="oms", receiver_id="empty",
        call_id="first", callback_id="callback-1", raw_sha256=sha256(raw).hexdigest(),
    )


def empty_ledger(binding, **changes):
    inputs = dict(empty=binding, intent=None, decision=None, accepted=None,
                  cash={"USD": "1000.00"}, live_enabled=False, allow_options=False)
    return Ledger(**{**inputs, **changes})


def assert_untouched(book):
    assert book._order is None and book._opening == {"USD": 100000}
    assert book._inbox == [] and book._journal == () and book._committed == 0
    assert book._mismatch is None


@pytest.mark.parametrize("foreign,source,reason", [
    (True, SOURCE, "ENVIRONMENT_MISMATCH"),
    (True, "OTHER", "SOURCE_UNTRUSTED"),
    (False, SOURCE, "NO_BOUND_ORDER"),
])
def test_s204_quarantine_before_intake(chain, reports, foreign, source, reason, monkeypatch):
    raw = reports[1] if foreign else reports[0]
    binding = intake(chain, raw)
    book = empty_ledger(binding)
    assert_untouched(book)
    assert book._quarantine == []

    # Observe the original receipt and E/M/X mutation boundaries, even if
    # a later rollback would leave both endpoints empty.
    def unexpected(*args, **kwargs):
        pytest.fail("empty consumer entered the bound delivery or booking path")

    monkeypatch.setattr(_Delivery, "capture", unexpected)
    monkeypatch.setattr(_Book, "apply", unexpected)
    result = book.consume(raw, source=source, callback_id=binding.callback_id)
    assert result == "QUARANTINE"
    assert_untouched(book)
    row = book.quarantine_audit(pin=binding.pin, call_id=binding.call_id)
    assert row.binding == binding and row.binding is not binding
    assert row.callback_id == binding.callback_id and row.source == source
    assert row.raw_sha256 == sha256(raw).hexdigest()
    assert (row.ordinal, row.reason, row.result) == (1, reason, result)
    assert UUID(row.audit_id).version == 4
    assert book._quarantine == [row] and book._quarantine[0] is not row
    with pytest.raises(HistoryError, match="EMPTY_INTAKE_SPENT"):
        book.consume(raw, source=source, callback_id=binding.callback_id)
    assert book.quarantine_audit(pin=binding.pin, call_id=binding.call_id) == row
    assert_untouched(book)


@pytest.mark.parametrize("wrong_callback", [False, True])
def test_empty_wrong_delivery_spends_attempt(chain, reports, wrong_callback):
    control, raw = reports
    binding = intake(chain, raw)
    book = empty_ledger(binding)
    with pytest.raises(HistoryError, match="EMPTY_INTAKE_MISMATCH"):
        book.consume(raw if wrong_callback else control, source=SOURCE,
                     callback_id="other" if wrong_callback else binding.callback_id)
    with pytest.raises(HistoryError, match="EMPTY_INTAKE_SPENT"):
        book.consume(raw, source=SOURCE, callback_id=binding.callback_id)
    with pytest.raises(HistoryError, match="NO_UNIQUE_QUARANTINE"):
        book.quarantine_audit(pin=binding.pin, call_id=binding.call_id)
    assert_untouched(book)


def test_empty_audit_cannot_cross_calls_or_replace_account(chain, reports):
    raw = reports[1]
    binding = intake(chain, raw)
    book = empty_ledger(binding)
    assert book.consume(raw, source=SOURCE, callback_id=binding.callback_id) == "QUARANTINE"
    for pin, call in ((binding.pin, "other"), (binding.pin[:-1] + ("other",), binding.call_id)):
        with pytest.raises(HistoryError, match="NO_UNIQUE_QUARANTINE"):
            book.quarantine_audit(pin=pin, call_id=call)
    for read in (book.account, book.audit, book.recover):
        with pytest.raises(HistoryError, match="NO_BOUND_ORDER"):
            read()
    book._quarantine[0] = replace(book._quarantine[0], reason="OTHER")
    with pytest.raises(HistoryError, match="QUARANTINE_MISMATCH"):
        book.quarantine_audit(pin=binding.pin, call_id=binding.call_id)
    assert_untouched(book)


def test_empty_mode_excludes_accepted_inputs(chain, reports, setup_order):
    binding = intake(chain, reports[1])
    for field in ("intent", "decision", "accepted"):
        with pytest.raises(ValueError, match="INVALID_EMPTY_LEDGER"):
            empty_ledger(binding, **{field: setup_order[field]})
    with pytest.raises(ValueError, match="INVALID_EMPTY_LEDGER"):
        empty_ledger(binding, cash={"USD": "999.99"})
    for flag in ("live_enabled", "allow_options"):
        with pytest.raises(ValueError, match="CONFIG_UNSAFE"):
            empty_ledger(binding, **{flag: True})
    with pytest.raises(ValueError, match="INVALID_EMPTY_INTAKE"):
        replace(binding, pin=(*binding.pin[:3], "LIVE", *binding.pin[4:]))


def test_bound_order_can_still_book_same_keys_once(ledger, reports):
    control, foreign = reports
    before = ledger.account()
    assert before["reserved_usd"] == "100.00"
    assert ledger.consume(foreign, source=SOURCE, callback_id="foreign") == "QUARANTINE"
    assert ledger.account() == before and ledger.audit() == []
    assert ledger.consume(control, source=SOURCE, callback_id="ok") == "BOOKED"
    assert ledger.consume(control, source=SOURCE, callback_id="again") == "DUPLICATE"
    view = ledger.account()
    assert view["cash"] == {"USD": "900.00", "HKD": "12.34"}
    assert (view["position"]["qty"], view["reserved_usd"], view["batch_count"]) == ("10", "0.00", 1)
    assert [row["callback_id"] for row in ledger.audit()] == ["ok", "again"]
