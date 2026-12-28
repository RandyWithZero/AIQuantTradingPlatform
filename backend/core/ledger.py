"""Single accepted simulator order or explicitly bound empty ledger. No transport or DB."""

import json
import re
from dataclasses import asdict, dataclass, field, replace
from hashlib import sha256
from threading import Lock
from uuid import uuid4

from .contracts import Acceptance, Order, SCOPE, SOURCE, amount, cents, decode, digest


@dataclass(frozen=True)
class EmptyRead:
    """Trusted test adapter's rejected T1. No callback, account grant or order."""

    database: str
    schema: str
    t1_xid: str
    scope: tuple[str, str]

    def __post_init__(self):
        if (type(self.scope) is not tuple or not all(type(v) is str for v in self.scope)
                or self.scope != SCOPE
                or not all(type(v) is str and v.strip() for v in (self.database, self.schema))
                or type(self.t1_xid) is not str or not re.fullmatch(r"[1-9][0-9]{0,19}", self.t1_xid)
                or int(self.t1_xid) >= 2**64):
            raise ValueError("INVALID_EMPTY_READ")


@dataclass(frozen=True)
class EmptyIntake:
    """One pre-registered call from the trusted adapter. Never derive this from the report."""

    pin: tuple[str, ...]  # database, schema, run, environment, account, source, instance, generation
    ref: str
    caller_id: str
    receiver_id: str
    call_id: str
    callback_id: str
    raw_sha256: str

    def __post_init__(self):
        if (type(self.pin) is not tuple or len(self.pin) != 8
                or not all(type(v) is str and v.strip() for v in (
                    *self.pin, self.ref, self.caller_id, self.receiver_id, self.call_id,
                    self.callback_id, self.raw_sha256))
                or self.pin[3:6] != (*SCOPE, SOURCE)
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", self.callback_id)
                or not re.fullmatch(r"[0-9a-f]{64}", self.raw_sha256)):
            raise ValueError("INVALID_EMPTY_INTAKE")


@dataclass(frozen=True)
class QuarantineAudit:
    binding: EmptyIntake
    ordinal: int
    source: str
    callback_id: str
    raw_sha256: str
    reason: str
    result: str
    audit_id: str


@dataclass(frozen=True)
class Batch:
    execution_id: str
    shares: int
    securities_debit: str
    cash_credit: str


@dataclass
class _Book:
    """Rebuilt exclusively from committed receipts, never a second source of truth."""

    order: Order
    cash: dict[str, int]
    shares: int = 0
    status: str = "ACCEPTED"
    sequence: int = 0
    hold: str | None = None
    events: dict = field(default_factory=dict)
    messages: dict = field(default_factory=dict)
    fills: dict = field(default_factory=dict)
    corrections: dict = field(default_factory=dict)

    def snapshot(self):
        remaining = self.order.quantity - self.shares
        reserved = remaining * self.order.limit
        return {
            "environment": SCOPE[0], "account_id": SCOPE[1], "schema_version": "1.0.0",
            "cash": {code: amount(value) for code, value in self.cash.items()},
            "reserved_usd": amount(reserved),
            "available_usd": amount(self.cash["USD"] - reserved),
            "position": {"instrument_id": "SYNTH", "qty_unit": "SHARE", "qty": str(self.shares)},
            "batch_count": len(self.fills), "status": self.status, "hold": self.hold,
            "fx_as_of": None, "total_value": None,
        }

    def stop(self, reason):
        self.hold = self.hold or reason
        return reason, None

    def apply(self, event) -> tuple[str, Batch | None]:
        # N and source are fixed by the instance and validated before intake.
        p = event["payload"]
        e, m = event["event_id"], p["report_id"]
        message = {k: v for k, v in p.items() if k != "source_sequence"}
        if self.events.get(e, event) != event or self.messages.get(m, message) != message:
            return self.stop("ALIAS_CONFLICT")

        kind = p["event_kind"]
        economics = {k: v for k, v in message.items() if k != "report_id"}
        batch = None
        if kind == "FILL":
            key = p["execution_id"]
            if key in self.fills:
                if self.fills[key] != economics:
                    return self.stop("EXECUTION_CONFLICT")
                result = "DUPLICATE"
            else:
                if self.hold:
                    return "QUARANTINE", None
                qty, price = int(p["qty_delta"]), cents(p["price"])
                if qty + self.shares > self.order.quantity or price > self.order.limit:
                    return self.stop("LIMIT_EXCEEDED")
                cost = qty * price
                batch = Batch(key, qty, amount(cost), amount(cost))
                self.fills[key] = economics
                self.cash["USD"] -= cost
                self.shares += qty
                if self.shares == self.order.quantity:
                    self.status = "FILLED"
                elif self.status != "CANCEL_PENDING":
                    self.status = "PARTIAL"
                result = "BOOKED"
        elif kind == "CORRECTION":
            key = p["correction_id"]
            if key in self.corrections:
                if self.corrections[key] != economics:
                    return self.stop("CORRECTION_CONFLICT")
                result = "DUPLICATE"
            else:
                self.corrections[key] = economics
                result = ("NEEDS_REVIEW" if p["original_execution_id"] in self.fills
                          else "UNKNOWN_EXECUTION")
                self.stop(result)
        else:
            status, sequence = p["status"], int(p["source_sequence"])
            # Terminal notices cannot release a reservation or replace missing fills.
            if status in {"REJECTED", "EXPIRED", "CANCELLED"} or (
                status == "FILLED" and self.shares != self.order.quantity
            ):
                self.stop("RECONCILE_REQUIRED")
            if sequence > self.sequence:
                self.sequence = sequence
                if self.status != "FILLED" and status == "CANCEL_PENDING":
                    self.status = status
                elif self.status == "ACCEPTED" and status == "ACK":
                    self.status = status
            result = "DUPLICATE" if m in self.messages else "STATUS"
        self.events[e], self.messages[m] = event, message
        return result, batch


@dataclass(frozen=True)
class _Delivery:
    ordinal: int
    callback_id: str
    raw: bytes
    fingerprint: str

    @classmethod
    def capture(cls, ordinal, callback_id, raw, binding):
        fingerprint = digest([binding, ordinal, callback_id, sha256(raw).hexdigest()])
        return cls(ordinal, callback_id, raw, fingerprint)


@dataclass(frozen=True)
class _Receipt:
    delivery: _Delivery
    audit: bytes
    batch: Batch | None


class HistoryError(RuntimeError):
    """Inconsistent simulator history. Do not post, repair or serve balances."""


class Ledger:
    def __init__(self, *, intent: bytes | None, decision: bytes | None, accepted: Acceptance | None,
                 cash: dict[str, str], live_enabled: bool, allow_options: bool,
                 empty: EmptyIntake | EmptyRead | None = None):
        if live_enabled is not False or allow_options is not False:
            raise ValueError("CONFIG_UNSAFE")
        self._empty = None
        if empty is None:
            self._order = Order.bind(intent, decision, accepted)
        else:
            if (type(empty) not in (EmptyIntake, EmptyRead) or not (intent is decision is accepted is None)
                    or type(cash) is not dict or cash != {"USD": "1000.00"}):
                raise ValueError("INVALID_EMPTY_LEDGER")
            self._empty = replace(empty)
            self._account_calls = 0
            self._attempts = 0
            self._quarantine_digest = None
            self._order = None
        if "USD" not in cash or any(not re.fullmatch("[A-Z]{3}", code) for code in cash):
            raise ValueError("CURRENCY_MISMATCH")
        self._opening = {code: cents(value) for code, value in cash.items()}
        if empty is None and self._opening["USD"] < cents(accepted.reserved_amount):
            raise ValueError("INSUFFICIENT_FUNDS")
        self._lock = Lock()
        self._inbox: list[_Delivery] = []
        self._journal: tuple[_Receipt, ...] = ()
        self._committed = 0
        self._binding = digest([asdict(self._order if empty is None else self._empty), self._opening])
        self._quarantine = []
        self._mismatch = None

    def _stage(self, book, item):
        if item != _Delivery.capture(item.ordinal, item.callback_id, item.raw, self._binding):
            raise HistoryError("BINDING_MISMATCH")
        event = json.loads(item.raw)
        before = book.snapshot()
        result, batch = book.apply(event)
        after = book.snapshot()
        accepted = self._order.acceptance
        row = {
            "environment": SCOPE[0], "account_id": SCOPE[1], "role": "LOCAL_GATEWAY",
            "action": event["payload"]["event_kind"], "source": SOURCE,
            "schema_version": event["schema_version"], "event_id": event["event_id"],
            "correlation_id": event["correlation_id"], "trace_id": event["trace_id"],
            "causation_id": event["causation_id"], "report_id": event["payload"]["report_id"],
            "received_sequence": item.ordinal, "callback_id": item.callback_id,
            "recorded_at": event["recorded_at"], "occurred_at": event["occurred_at"],
            "attempt_id": accepted.attempt_id, "epoch": accepted.epoch,
            "reservation_id": accepted.reservation_id, "intent_hash": accepted.intent_hash,
            "strategy_version": self._order.strategy_version, "policy_hash": self._order.policy_hash,
            "decision_hash": accepted.decision_hash, "event_hash": digest(event),
            "transaction_id": item.fingerprint, "binding_hash": self._binding,
            "execution_id": event["payload"].get("execution_id"),
            "correction_id": event["payload"].get("correction_id"),
            "original_execution_id": event["payload"].get("original_execution_id"),
            "reason_code": event["payload"].get("reason_code"),
            "source_sequence": event["payload"]["source_sequence"],
            "result": result, "watermark": None,
            "before": before, "after": after, "batch": asdict(batch) if batch else None,
        }
        return _Receipt(item, json.dumps(row, sort_keys=True).encode(), batch)

    def _rebuild(self):
        if self._empty is not None:
            raise HistoryError("NO_BOUND_ORDER")
        if (len(self._journal) != self._committed or self._committed > len(self._inbox)
                or self._binding != digest([asdict(self._order), self._opening])):
            raise HistoryError("INCOMPLETE_HISTORY")
        book = _Book(self._order, self._opening.copy())
        for i, receipt in enumerate(self._journal, 1):
            if (receipt.delivery.ordinal != i or receipt.delivery != self._inbox[i - 1]
                    or self._stage(book, receipt.delivery) != receipt):
                raise HistoryError("INVALID_RECEIPT")
        return book

    def _commit(self, receipt):
        # Readers share the lock. A cursor mismatch stops recovery, never infers a new fill.
        self._journal += (receipt,)
        self._committed += 1

    def _restore_receipt(self, raw, callback_id, audit):
        """Replay a persisted prefix on a private new instance without another intake."""
        self._order.report(raw)
        item = _Delivery.capture(self._committed + 1, callback_id, raw, self._binding)
        receipt = self._stage(self._rebuild(), item)
        if receipt.audit != json.dumps(audit, sort_keys=True).encode():
            raise HistoryError("T4_AUDIT")
        self._inbox.append(item)
        self._commit(receipt)

    def _drain(self):
        if self._mismatch:
            raise HistoryError("HOLD")
        book = self._rebuild()
        results = []
        for item in self._inbox[len(self._journal):]:
            if item.ordinal != len(self._journal) + 1:
                raise HistoryError("INBOX_GAP")
            receipt = self._stage(book, item)
            self._commit(receipt)
            results.append(json.loads(receipt.audit)["result"])
        return results

    def _next_delivery(self, raw, callback_id):
        return _Delivery.capture(len(self._inbox) + 1, callback_id, raw, self._binding)

    def consume(self, raw: bytes, *, source: str, callback_id: str) -> str:
        """Internal trusted adapter only. HTTP never exposes this method."""
        if self._empty is None and not isinstance(raw, bytes):
            raise TypeError("Expected immutable event bytes")
        with self._lock:
            binding = self._empty
            if type(binding) is EmptyRead:
                raise HistoryError("NO_BOUND_ORDER")
            if binding is not None:
                self._attempts += 1
                if self._attempts != 1:
                    raise HistoryError("EMPTY_INTAKE_SPENT")
                if (type(raw) is not bytes or type(source) is not str or type(callback_id) is not str
                        or callback_id != binding.callback_id or sha256(raw).hexdigest() != binding.raw_sha256
                        or self._binding != digest([asdict(binding), self._opening])
                        or self._opening != {"USD": 100000}
                        or self._order is not None or self._inbox or self._journal or self._quarantine
                        or self._committed or self._mismatch is not None):
                    raise HistoryError("EMPTY_INTAKE_MISMATCH")
            try:
                if source != SOURCE or not isinstance(callback_id, str) or not re.fullmatch(
                    r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,95}", callback_id
                ):
                    raise ValueError("SOURCE_UNTRUSTED")
                if binding is not None:
                    decode(raw, "ExecutionReport")
                    raise ValueError("NO_BOUND_ORDER")
                self._order.report(raw)
            except ValueError as error:
                if binding is not None:
                    record = QuarantineAudit(binding, self._attempts, source, callback_id, sha256(raw).hexdigest(),
                                             str(error), "QUARANTINE", str(uuid4()))
                    stamp = digest(asdict(record))
                    self._quarantine.append(record)
                    if len(self._quarantine) != 1 or self._quarantine[0] is not record:
                        raise HistoryError("QUARANTINE_NOT_RECORDED")
                    self._quarantine_digest = stamp
                    return record.result
                # Unbound input never creates a key, audit row or hold under A.
                self._quarantine.append((sha256(raw).hexdigest(), str(error)))
                return "QUARANTINE"
            self._inbox.append(self._next_delivery(raw, callback_id))
            return self._drain()[-1]

    def quarantine_audit(self, *, pin: tuple[str, ...], call_id: str) -> QuarantineAudit:
        """Internal read by original call, never an account API or a custody proof."""
        with self._lock:
            binding = self._empty
            if (type(binding) is not EmptyIntake or type(pin) is not tuple or not all(type(v) is str for v in pin)
                    or pin != binding.pin or type(call_id) is not str or call_id != binding.call_id
                    or self._binding != digest([asdict(binding), self._opening])
                    or self._quarantine_digest is None or len(self._quarantine) != 1):
                raise HistoryError("NO_UNIQUE_QUARANTINE")
            record = self._quarantine[0]
            if (type(record) is not QuarantineAudit or type(record.binding) is not EmptyIntake
                    or record.binding != binding or digest(asdict(record)) != self._quarantine_digest
                    or record.callback_id != binding.callback_id or record.raw_sha256 != binding.raw_sha256):
                raise HistoryError("QUARANTINE_MISMATCH")
            return replace(record, binding=replace(record.binding))

    def recover(self) -> list[str]:
        with self._lock:
            return self._drain()

    def empty_read_attempts(self, binding: EmptyRead) -> int:
        """Local account entry count only. Never infer independent coverage from it."""
        with self._lock:
            if (type(binding) is not EmptyRead or type(self._empty) is not EmptyRead
                    or self._empty != binding or self._binding != digest([asdict(binding), self._opening])
                    or self._opening != {"USD": 100000} or self._order is not None
                    or self._inbox or self._journal or self._committed or self._quarantine
                    or self._mismatch is not None or type(self._account_calls) is not int):
                raise HistoryError("EMPTY_READ_MISMATCH")
            return self._account_calls

    def account(self) -> dict:
        with self._lock:
            if type(self._empty) is EmptyRead:
                self._account_calls += 1
            view = self._rebuild().snapshot()
            if self._mismatch or len(self._inbox) != len(self._journal):
                view["hold"] = "RECONCILE_REQUIRED"
            return view

    def audit(self) -> list[dict]:
        with self._lock:
            self._rebuild()
            rows = [json.loads(row.audit) for row in self._journal]
            if self._mismatch:
                rows.append(json.loads(self._mismatch))
            return rows

    def reconcile(self, *, scope: tuple[str, str], source: str, cash: dict[str, str],
                  shares: str, reserved_usd: str) -> bool:
        """Compare a synthetic snapshot. No H7 authority to backfill or release."""
        with self._lock:
            if scope != SCOPE or source != SOURCE:
                raise ValueError("FORBIDDEN")
            view = self._rebuild().snapshot()
            if self._mismatch:
                return False
            differences = []
            if len(self._inbox) != len(self._journal):
                differences.append("PENDING_DELIVERY")
            if view["cash"] != cash:
                differences.append("CASH_MISMATCH")
            if view["position"]["qty"] != shares:
                differences.append("POSITION_MISMATCH")
            if view["reserved_usd"] != reserved_usd:
                differences.append("RESERVATION_MISMATCH")
            if differences:
                self._mismatch = json.dumps({
                    "environment": SCOPE[0], "account_id": SCOPE[1], "source": SOURCE,
                    "action": "RECONCILE", "result": "HOLD", "reasons": differences,
                    "before": view, "received_sequence": len(self._inbox),
                })
            return not (self._mismatch or view["hold"])
