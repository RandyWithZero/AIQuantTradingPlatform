"""S20.4 on the reject-only Ledger. No order or grant is issued.

In the isolated Ops data container with EmptyIntake available:
python -m pytest tests/acceptance/simulator/qa03_s20.py -vv -s -rs -p no:cacheprovider

The three callbacks use fresh ledgers. The fourth node checks the observer.
Only the current thread's v1 intake and writer paths are observed. This does
not attest other processes, durable source history or network isolation.
"""

import json
import os
import sys
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from backend.core import ledger
from backend.core.contracts import SCOPE, SOURCE, decode, digest
from backend.oms import stock, store
from backend.risk.dispatch import existing_access
from backend.simulator import evidence as sim
from backend.simulator.gateway import Gateway
from tests.risk.conftest import ctx, vectors  # noqa: F401


INPUT = Path(__file__).with_name("synthetic-inputs.json")
CHECKSUM = "8f83cadc87df459e18762c30d2f66ec742e12aed3cb8db42309e8950f6fc5390"


def emit(step, **fields):
    print(json.dumps(dict(step=step, **fields), sort_keys=True, default=str), flush=True)


def wire(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def ms(value):
    delta = datetime.fromisoformat(value) - sim.START
    return delta // timedelta(milliseconds=1)


def project(qa, ctx, vectors):
    sample, auth, policy = qa["intent"], qa["authorization"], qa["policy"]
    assert (policy["environment"], policy["allowed_account"]) == SCOPE
    assert policy["live_enabled"] is policy["allow_options"] is False
    assert auth["intent_alias"] == sample["alias"] == "I" and auth["alias"] == "A1"
    assert (auth["environment"], auth["account"]) == (sample["environment"], sample["account"]) == SCOPE
    assert ms(qa["clock_utc"]) == ms(ctx.now) == 0
    assert ms(auth["expires_at"]) == ms(ctx.mandate.expires_at) == 60000
    quote = dict(qa["quote"])
    quote["instrument_id"] = quote.pop("instrument")
    source_time = datetime.fromisoformat(quote["source_time"])
    quote["source_time"] = source_time.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    assert ms(quote["source_time"]) == -1000
    assert quote == json.loads(ctx.evidence)

    # Only use the v1 envelope shapes. No demo business identity or signed event.
    signal, intent = vectors[:2]
    trace, correlation, signal_id, run = (str(uuid4()) for _ in range(4))
    for event in signal, intent:
        event.update(event_id=str(uuid4()), trace_id=trace, correlation_id=correlation)
        event["payload"].update(signal_id=signal_id, strategy_run_id=run,
                                strategy_version=sample["strategy_version"],
                                evidence_snapshot=sample["evidence_snapshot"],
                                instrument_id=sample["instrument"], security_type=sample["security_type"])
    signal["payload"]["target_qty"] = sample["quantity"]
    intent["causation_id"] = signal["event_id"]
    order = intent["payload"]
    order.update(intent_id=str(uuid4()), idempotency_key=sample["idempotency_key"],
                 side=sample["side"], qty=sample["quantity"], limit_price=sample["limit_price"],
                 currency=sample["currency"])
    order.pop("intent_hash")
    order["intent_hash"] = digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=order))
    mandate = replace(ctx.mandate, strategy_run_id=run, strategy_version="qa-synthetic-v1")
    return wire(intent), replace(ctx, signal=wire(signal), mandate=mandate)


@pytest.fixture(autouse=True)
def isolated_run():
    if not __debug__ or os.getenv("DATA01_OPS_TEST") != "1":
        pytest.fail("Requires an approved isolated Ops data run")


@pytest.fixture
def e1(ctx, vectors):
    data = INPUT.read_bytes()
    assert sha256(data).hexdigest() == CHECKSUM
    qa = json.loads(data)
    case, = (s for s in qa["scenarios"] if s["id"] == "S20")
    variant = case["variants"][3]
    assert case["input"] == "I" and case["oracle"] == "unchanged"
    assert case["actions"] == ["inject_locally_at_consumer_for_execution_else_attempt_submit"]
    assert variant == {"execution_environment": "LIVE"}
    original, inputs = project(qa, ctx, vectors)
    initial = qa["initial_state"]
    assert initial["account"] == SCOPE[1] and initial["currency"] == "USD"
    assert initial["positions"] == {"SYNTH": "0"} and initial["cash"] == "1000.00"
    assert inputs.portfolio.shares == inputs.portfolio.reserved_cents == 0
    assert inputs.portfolio.cash_cents == 100000 and not inputs.portfolio.outstanding
    caller = replace(inputs.session, principal=sim.DOMAIN[3], role=SOURCE, operation="REPORT")
    assert existing_access(caller, "REPORT", SCOPE)
    intent = decode(original, "OrderIntent")
    order, fill = intent["payload"], qa["executions"]["E1"]
    ref = order["intent_id"]
    assert fill["order_alias"] == "I" and fill["execution_id"] == "qa-e1"
    assert fill["quantity_delta"] == order["qty"] == "10"
    assert fill["price"] == order["limit_price"] == "10.00" and fill["fee"] == "0.00"
    payload = dict(source=SOURCE, source_sequence="2", report_id=str(uuid4()),
                   intent_id=ref, client_order_ref=ref, event_kind="FILL",
                   execution_id=fill["execution_id"], qty_delta=fill["quantity_delta"],
                   price=fill["price"], fee=fill["fee"],
                   **{k: order[k] for k in ("instrument_id", "security_type", "qty_unit", "side", "currency")})
    # A synthetic report has its own IDs. No fake acceptance or decision.
    event = dict(intent, event_type="ExecutionReport", event_id=str(uuid4()),
                 causation_id=str(uuid4()), payload=payload)
    control = wire(event)
    assert decode(control, "ExecutionReport") == event
    foreign = wire(dict(event, environment=variant["execution_environment"]))
    assert foreign != control
    assert foreign == control.replace(b'"environment":"SIMULATOR"', b'"environment":"LIVE"', 1)
    emit("S20.4", fixture=CHECKSUM, intent=sha256(original).hexdigest(),
         key=order["idempotency_key"], ref=ref, role=caller.role, control=sha256(control).hexdigest(),
         event=event["event_id"], report=payload["report_id"], execution=fill["execution_id"])
    return ref, control, foreign, inputs.portfolio, qa["oracles"][case["oracle"]]


@contextmanager
def observe(inbox):
    """Check v1 book creation and writer calls, not arbitrary dict mutations."""
    forbidden = {stock._release.__code__, store.Locked.add.__code__,
                 ledger._Delivery.capture.__func__.__code__,
                 ledger._Book.__init__.__code__, ledger._Book.apply.__code__,
                 ledger.Ledger._commit.__code__, Gateway.submit.__code__,
                 Gateway.match.__code__, Gateway._commit.__code__}
    calls, writes = [], []

    def trace(frame, event, arg):
        if event == "call":
            if frame.f_code is ledger.Ledger.consume.__code__:
                args = frame.f_locals
                calls.append((args["self"], args["raw"], args["source"], args["callback_id"]))
            if frame.f_code in forbidden:
                writes.append(frame.f_code.co_qualname)
        elif event == "c_call" and getattr(arg, "__self__", None) is inbox:
            if arg.__name__ in ("append", "insert", "extend"):
                writes.append("inbox." + arg.__name__)

    # Never displace a pre-existing profiler. This is not the independent O5 monitor.
    assert sys.getprofile() is None
    sys.setprofile(trace)
    try:
        yield calls, writes
        assert sys.getprofile() is trace
    finally:
        if sys.getprofile() is trace:
            sys.setprofile(None)
    assert not writes, f"Unexpected intake or business activity: {writes}"


def test_s20_transient_keys(e1):
    """Empty intake cannot rebuild the _Book that owns events, messages and fills."""
    ref, _, changed, _, _ = e1
    book, binding = empty_ledger(ref, changed)
    before = empty_state(book)
    with observe(book._inbox) as (calls, _):
        with pytest.raises(ledger.HistoryError, match="^NO_BOUND_ORDER$"):
            book.account()
    assert not calls and book._attempts == 0 and book._empty == binding
    assert empty_state(book) == before

    # Only the list probe exercises a transient mutation. No fabricated key store.
    inbox = []
    with pytest.raises(AssertionError, match="inbox.append"):
        with observe(inbox):
            inbox.append(binding.callback_id)
            inbox.pop()
    assert inbox == []


def empty_state(book):
    # Empty mode has no account view. Only an order can reserve funds and
    # only committed receipts can change opening cash or create positions.
    assert type(book._empty) is ledger.EmptyIntake
    assert book._order is None and book._mismatch is None
    assert not any(isinstance(value, ledger._Book) for value in vars(book).values())
    assert not any(hasattr(book, key) for key in ("events", "messages", "fills"))
    assert book._inbox == [] and book._journal == () and book._committed == 0
    assert book._opening == {"USD": 100000}
    return dict(cash=ledger.amount(book._opening["USD"]), ledger_business_events=len(book._journal),
                inbox=len(book._inbox), order=book._order)


def empty_ledger(ref, raw):
    binding = ledger.EmptyIntake(
        pin=("memory", "qa03", str(uuid4()), *sim.DOMAIN, sim.GENERATION),
        ref=ref, caller_id=sim.DOMAIN[3], receiver_id=str(uuid4()), call_id=str(uuid4()),
        callback_id=str(uuid4()), raw_sha256=sha256(raw).hexdigest(),
    )
    book = ledger.Ledger(intent=None, decision=None, accepted=None, empty=binding,
                         cash={"USD": "1000.00"}, live_enabled=False, allow_options=False)
    assert book._quarantine == [] and book._attempts == 0
    return book, binding


@pytest.mark.parametrize("foreign,source,reason", [
    pytest.param(True, SOURCE, "ENVIRONMENT_MISMATCH", id="execution_live"),
    pytest.param(False, "OTHER_SIM", "SOURCE_UNTRUSTED", id="wrong_source"),
    pytest.param(False, SOURCE, "NO_BOUND_ORDER", id="no_order"),
])
def test_s20_empty_consumer(e1, foreign, source, reason):
    ref, control, changed, portfolio, oracle = e1
    raw = changed if foreign else control
    book, binding = empty_ledger(ref, raw)
    before = empty_state(book)
    emit("before", state=before, ref=ref, run=binding.pin[2], call=binding.call_id,
         callback=binding.callback_id, source=source, raw=binding.raw_sha256)
    with observe(book._inbox) as (calls, writes):
        result = book.consume(raw, source=source, callback_id=binding.callback_id)
        after = empty_state(book)
        row = book.quarantine_audit(pin=binding.pin, call_id=binding.call_id)
    (receiver, delivered, transport, callback), = calls
    assert receiver is book and delivered is raw
    assert (transport, callback) == (source, binding.callback_id)
    assert result == row.result == "QUARANTINE" and row.reason == reason
    assert row.binding == binding and row.callback_id == binding.callback_id
    assert row.source == source and row.raw_sha256 == binding.raw_sha256
    assert type(row.ordinal) is int and row.ordinal == book._attempts == 1
    assert row.audit_id and book._quarantine == [row] and row is not book._quarantine[0]
    assert before == after == empty_state(book)
    # Local path only. Without an order, delivery or journal, there is
    # no transition from the initial position or reservation.
    local = dict(calls=writes.count(Gateway.submit.__qualname__),
                 submissions=writes.count(Gateway._commit.__qualname__),
                 ledger_business_events=after["ledger_business_events"],
                 cash=after["cash"], position=str(portfolio.shares),
                 reserved=ledger.amount(portfolio.reserved_cents),
                 releases=writes.count(stock._release.__qualname__))
    assert local == oracle
    emit("after", state=after, local=local, call=binding.call_id, callback=row.callback_id,
         audit=row.audit_id, result=result, reason=row.reason, consumer_calls=len(calls))
