"""Sequential contract oracle for one synthetic universe. No I/O or service code."""
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from ledger import Hold, check_balances, previously_released
from test_vectors import CHAIN, EVENT, POLICY, digest, intent_hash, preview_errors

ORDER = CHAIN[1]["payload"]
REF = ORDER["intent_id"]
START = datetime.fromisoformat(CHAIN[2]["occurred_at"])
SCOPE = ("SIMULATOR", "A", "LOCAL_SIM", "sim1")
CALLBACK_PROOF_VERSION = 3
ACCEPT_POSITION = 7
SEAL_POSITION = 2


def scenario(qty="10", limit="10.00"):
    """Independent test setup. Never derive this approved fixture from an incoming message."""
    signal, intent, decision = deepcopy(CHAIN[:3])
    signal["payload"]["target_qty"] = qty
    order = intent["payload"]
    order.update(qty=qty, limit_price=limit)
    order["intent_hash"] = intent_hash(intent)
    amount = str(int(qty) * Decimal(limit))
    decision["payload"].update(intent_hash=order["intent_hash"], max_qty=qty,
                               reserved_amount=amount, max_notional=amount)
    return signal, intent, decision


@dataclass(frozen=True)
class Grant:
    issuer: str
    decision_event: str
    decision_hash: str
    authorization_id: str
    valid_from: int
    expires: int
    risk_version: int


@dataclass(frozen=True)
class Attempt:
    scope: tuple
    ref: str
    key: str
    order_hash: str
    decision_id: str
    reservation_id: str
    grant: Grant
    attempt_id: str
    owner: str
    epoch: int
    lease_end: int


@dataclass(frozen=True)
class DeliveryReceipt:
    """Local facts at intake, independent of the optional execution link."""
    accepted: Attempt | None
    mapped: bool
    fingerprint: str

    @classmethod
    def capture(cls, ordinal, revision, accepted, mapped, event, result):
        binding = asdict(accepted) if accepted else None
        return cls(accepted, mapped, digest((SCOPE, ordinal, revision, binding, mapped, event, result)))

    def needs_link(self, event, result, trusted):
        # An unmapped but accepted fill still establishes a timing constraint.
        if not bound_report(event, self.accepted, trusted):
            if result != "QUARANTINE":
                raise ValueError("unbound delivery accepted")
            return False
        fill = event["payload"]["event_kind"] == "FILL"
        if result == "QUARANTINE":
            return fill or self.mapped
        if not self.mapped:
            raise ValueError("unmapped delivery accepted")
        if fill and result in ("BOOKED", "EXECUTION_CONFLICT"):
            return True
        if ((fill and result == "DUPLICATE")
                or (event["payload"]["event_kind"] == "STATUS" and result == "STATUS")):
            return False
        raise ValueError("inconsistent delivery result")


class PendingDelivery(dict):
    """The original envelope plus immutable intake facts, committed together before H5."""

    def __init__(self, event, sequence, accepted, mapped):
        super().__init__(deepcopy(event))
        self.intake = DeliveryReceipt.capture(sequence, 0, accepted, mapped, self, "PENDING")

    def verify(self, sequence, book):
        fact = self.intake
        if (fact != DeliveryReceipt.capture(sequence, 0, fact.accepted, fact.mapped, self, "PENDING")
                or (fact.accepted is not None and book.outcome != ("ACCEPTED", fact.accepted))
                or (fact.mapped and (fact.accepted is None or fact.accepted.ref not in book.mapped))):
            raise Hold("INVALID_INTAKE")
        return fact


def bound_report(event, ticket, trusted):
    if (ticket is None or ticket.scope != SCOPE or not EVENT.is_valid(event)
            or event["event_type"] != "ExecutionReport"
            or event["event_id"] in {e["event_id"] for e in trusted}
            or event["causation_id"] != ticket.grant.decision_event):
        return False
    p = event["payload"]
    return ((event["environment"], event["account_id"], p["source"]) == SCOPE[:3]
            and p["intent_id"] == p["client_order_ref"] == ticket.ref)


@dataclass(frozen=True)
class CallbackLink:
    """Keep the original delivery and its position in the audit."""
    ordinal: int
    revision: int
    execution: str | None
    event_id: str
    report_id: str
    fingerprint: str

    @classmethod
    def capture(cls, ordinal, revision, event):
        p = event["payload"]
        execution = p["execution_id"] if p["event_kind"] == "FILL" else None
        return cls(ordinal, revision, execution, event["event_id"],
                   p["report_id"], digest(event))


def position(value):
    return type(value) is int and value > 0


def adjudicate(state, seen):
    """An H7 cut resolves only confirmed executions, never an absent one."""
    pending = state.unresolved | {x for _, x in state.awaiting}
    state.absent_disputes.update(pending - seen)
    state.unresolved.difference_update(seen)
    for x in seen:
        state.awaiting.pop((SCOPE[2], x), None)
    if not state.unresolved and not state.awaiting:
        state.order_conflicts.clear()


def alias_conflict(event, events, messages):
    p = event["payload"]
    e, m = event["event_id"], (p["source"], p["report_id"])
    return ((e in events and events[e] != event)
            or (m in messages and messages[m] != message_body(p)))


class DisputeHistory:
    """Reconstruct the pending indexes from verified facts, without repairing them."""

    def __init__(self):
        self.unresolved, self.absent_disputes, self.order_conflicts = set(), set(), set()
        self.disputes, self.awaiting = {}, {}

    def observe(self, ordinal, event, receipt, result, events, messages, executions):
        if result not in ("QUARANTINE", "EXECUTION_CONFLICT"):
            return
        p = event["payload"]
        conflict = receipt.mapped and alias_conflict(event, events, messages)
        if p["event_kind"] != "FILL":
            if conflict:
                self.order_conflicts.add(ordinal)
            return
        x = p["execution_id"]
        key = p["source"], x
        if conflict or result == "EXECUTION_CONFLICT":
            self.unresolved.add(x)
            self.disputes.setdefault(x, economics(p))
        elif not receipt.mapped or (key not in executions and
                                    (self.unresolved or self.awaiting or self.order_conflicts)):
            # Price or quantity rejection alone does not create a pending execution.
            self.awaiting.setdefault(key, economics(p))

    def verify(self, book):
        for name, expected in vars(self).items():
            actual = getattr(book, name, None)
            if type(actual) is not type(expected) or actual != expected:
                raise Hold("INVALID_DISPUTE_HISTORY")


def callback_bounds(book):
    """Recover per-X bounds from committed deliveries, including repeats and held fills."""
    if (not book.has_callback_evidence()
            or not all(map(position, book.delivery_receipts))
            or not all(map(position, book.callback_links))):
        raise Hold("MISSING_CALLBACK_HISTORY")
    first = {}
    events, messages, executions = {}, {}, {}
    booked = set()
    disputes = DisputeHistory()
    revision = linked = delivered = cut = 0
    known = {digest((k, asdict(v))): v for k, v in book.confirmations.items()}
    receipts = set()
    for ordinal, entry in enumerate(book.audit, 1):
        event, result = entry[:2]
        if event == "H7":
            pin = known.get(result)
            if (pin is None or pin.revision != revision or not position(entry[2])
                    or pin.watermark != entry[2] or entry[2] < cut):
                raise Hold("MISSING_HISTORY")
            for source, execution, fingerprint in pin.executions:
                key = source, execution
                if executions.setdefault(key, fingerprint) != fingerprint:
                    raise Hold("EXECUTION_REBOUND")
            adjudicate(disputes, {x for _, x, _ in pin.executions})
            receipts.add(result)
            cut = entry[2]
        if not isinstance(event, dict):
            continue
        if result in ("QUARANTINE", "EXECUTION_CONFLICT"):
            revision += 1
        # Determine the requirement from the original transaction, never from row length
        # or a later observation of this execution. A missing link cannot become optional.
        receipt = book.delivery_receipts.get(ordinal)
        if (not isinstance(receipt, DeliveryReceipt) or type(receipt.mapped) is not bool
                or (receipt.accepted is None and receipt.mapped)
                or (receipt.accepted is not None and book.outcome != ("ACCEPTED", receipt.accepted))
                or (receipt.mapped and receipt.accepted.ref not in book.mapped)
                or receipt != DeliveryReceipt.capture(ordinal, revision, receipt.accepted,
                                                       receipt.mapped, event, result)):
            raise Hold("INVALID_DELIVERY_RECEIPT")
        delivered += 1
        # Even a duplicate can establish a new immutable E or M alias.
        if result in ("BOOKED", "DUPLICATE", "STATUS"):
            payload = event["payload"]
            e, m = event["event_id"], (payload["source"], payload["report_id"])
            message = message_body(payload)
            if events.setdefault(e, event) != event or messages.setdefault(m, message) != message:
                raise Hold("ALIAS_REBOUND")
            if result != "STATUS":
                key = payload["source"], payload["execution_id"]
                fingerprint = digest(economics(payload))
                if result == "BOOKED":
                    if key in executions:
                        raise Hold("REPEATED_BOOKING")
                    executions[key] = fingerprint
                    booked.add(key[1])
                if executions.get(key) != fingerprint:
                    raise Hold("INVALID_DUPLICATE")
        if not receipt.needs_link(event, result, book.trusted):
            if len(entry) != 2 or ordinal in book.callback_links:
                raise Hold("UNEXPECTED_CALLBACK_LINK")
            continue
        if len(entry) == 2:
            raise Hold("MISSING_CALLBACK_HISTORY")
        link = book.callback_links.get(ordinal)
        expected = CallbackLink.capture(ordinal, revision, event)
        if (len(entry) != 3 or any(not isinstance(value, CallbackLink)
                                   or not position(value.ordinal) or type(value.revision) is not int
                                   or value != expected for value in (entry[2], link))):
            raise Hold("INVALID_CALLBACK_LINK")
        if link.execution is not None:
            first.setdefault(link.execution, (revision, cut))
        disputes.observe(ordinal, event, receipt, result, events, messages, executions)
        linked += 1
    required = book.callback_fills | set(book.disputes) | book.unresolved | {x for _, x in book.awaiting}
    if receipts != known.keys() or book.watermark != cut:
        raise Hold("MISSING_HISTORY")
    if (type(book.revision) is not int or revision != book.revision
            or delivered != len(book.delivery_receipts) or linked != len(book.callback_links)
            or not required.issubset(first)
            or any(i not in book.callback_links or book.callback_links[i].execution is not None
                   for i in book.order_conflicts)):
        raise Hold("MISSING_CALLBACK_HISTORY")
    disputes.verify(book)
    if events != book.events or messages != book.messages:
        raise Hold("INVALID_ALIAS_HISTORY")
    if booked != book.callback_fills or executions != {k: digest(v) for k, v in book.fills.items()}:
        raise Hold("INVALID_EXECUTION_HISTORY")
    return first


def message_body(payload):
    return {k: v for k, v in payload.items() if k != "source_sequence"}


def economics(payload):
    return {k: v for k, v in payload.items() if k not in ("report_id", "source_sequence")}


class Model:
    """A single order, with separate trusted inputs, local records and gateway outcome."""

    def __init__(self, fixture=None, *, grant_window=(0, 60000), options_only=False):
        self.signal, self.intent, self.decision = (
            (None, None, None) if options_only else deepcopy(fixture or scenario()))
        self.rejections = []
        self.allocations, self.outbox, self.batches = {}, set(), {}
        self.contracts = 0
        self.trusted = deepcopy((self.signal, self.intent, self.decision))
        self.intents, self.pending, self.attempts = {}, set(), set()
        self.orders, self.mapped = set(), set()
        self.issued = self.grant = self.consumed_by = self.attempt = None
        self.grant_digest = self.attempt_digest = None
        self.outcome = None
        self.outcome_at = None
        self.calls = 0
        self.owner, self.epoch, self.lease_end = "worker1", 1, 90000
        self.now, self.quote_at, self.positions_at = 0, -1000, 0
        self.grant_window = grant_window
        self.risk_version = 1
        self.enabled = self.connected = self.entitled = True
        self.revoked = self.killed = self.delayed = False
        self.clock_skew = 0
        self.unknown_since = None
        self.frozen = False
        self.cash, self.shares, self.reserved = Decimal("1000.00"), 0, Decimal("0.00")
        self.events, self.messages, self.fills = {}, {}, {}
        self.inbox, self.audit, self.disputes = [], [], {}
        self.releases = set()
        self.release_proof = None  # Only an H7 terminal can create this receipt.
        self.watermark = self.revision = 0
        self.confirmations = {}  # Committed H7 proof per scoped snapshot ID.
        self.callback_fills = set()
        self.callback_proof_version = CALLBACK_PROOF_VERSION
        self.delivery_receipts = {}
        self.callback_links = {}
        self.order_conflicts = set()  # Delivery ordinals, independent of execution IDs.
        self.absent_disputes = set()
        self.unresolved = set()  # An already booked X can still be disputed.
        self.awaiting = {}
        self.assignments, self.alarms = {}, set()

    def _approved(self, order):
        signal, intent, decision = self.signal, self.intent, self.decision
        if ((signal, intent, decision) != self.trusted or
                not all(EVENT.is_valid(e) for e in self.trusted) or
                order != intent["payload"] or decision["event_type"] != "RiskDecision"):
            return False
        risk, s = decision["payload"], signal["payload"]
        amount = Decimal(order["limit_price"]) * int(order["qty"])
        return (intent["causation_id"] == signal["event_id"]
                and decision["causation_id"] == intent["event_id"]
                and all(order[k] == s[k] for k in order.keys() & s.keys())
                and s["target_qty"] == order["qty"] and risk["allowed"] is True
                and risk["intent_id"] == order["intent_id"]
                and risk["intent_hash"] == intent_hash(intent) == order["intent_hash"]
                and risk["policy_hash"] == digest(POLICY)
                and risk["policy_version"] == POLICY["policy_version"]
                and risk["max_qty"] == order["qty"]
                and Decimal(risk["max_notional"]) == Decimal(risk["reserved_amount"]) == amount
                and amount <= self.cash
                and s["as_of"] <= risk["evaluated_at"] < risk["expires_at"] <= order["expires_at"]
                and datetime.fromisoformat(risk["expires_at"])
                <= START + timedelta(milliseconds=self.grant_window[1]))

    def _current(self):
        now = START + timedelta(milliseconds=self.now)
        risk = self.decision["payload"]
        return (self.enabled is self.connected is self.entitled is True
                and self.revoked is self.killed is self.delayed is False
                and POLICY["live_enabled"] is POLICY["allow_options"] is False
                and self.clock_skew == 0 and self.grant_window[0] <= self.now < self.grant_window[1]
                and self.quote_at is not None and self.positions_at is not None
                and 0 <= self.now - self.quote_at < POLICY["quote_max_age_ms_exclusive"]
                and 0 <= self.now - self.positions_at < POLICY["position_max_age_ms_exclusive"]
                and datetime.fromisoformat(risk["evaluated_at"]) <= now
                < datetime.fromisoformat(risk["expires_at"]))

    def _issuance(self):
        return Grant("synthetic-risk", self.decision["event_id"], digest(self.decision),
                     self.decision["payload"]["authorization_id"], *self.grant_window, self.risk_version)

    def receive(self, order, *, abort=False, observe=None):
        if not isinstance(order, dict):
            return "SCHEMA_INVALID"
        if order.get("security_type") == "OPTION":
            reasons = preview_errors(order)
            if observe:
                observe("before_commit", self)
            self.rejections.append(reasons)
            if observe:
                observe("before_reply", self)
            return reasons[0]
        if self.intent is None:
            return "DENIED"
        key = order.get("idempotency_key")
        if not isinstance(key, str):
            return "SCHEMA_INVALID"
        if type(getattr(self, "intents", None)) is not dict:
            self.unknown()
            return "ACCOUNT_FROZEN"
        if key in self.intents:
            return "REPLAY" if self.intents[key] == order else "INTENT_CONFLICT"
        if any(o["intent_id"] == order.get("intent_id") for o in self.intents.values()):
            return "INTENT_CONFLICT"
        if self.frozen or self.attempts - self.mapped:
            return "ACCOUNT_FROZEN"
        if not EVENT.is_valid(dict(self.intent, payload=order)):
            return "SCHEMA_INVALID"
        if not self._approved(order) or not self._current():
            return "DENIED"
        grant = self._issuance()
        amount = Decimal(self.decision["payload"]["reserved_amount"])
        if abort:
            raise RuntimeError("H1 before commit")
        self.intents[key] = deepcopy(order)
        self.pending.add(order["intent_id"])
        self.issued = self.grant = grant
        self.grant_digest = digest(asdict(grant))
        self.reserved = amount
        self.allocations[self.decision["payload"]["reservation_id"]] = amount
        self.outbox.add(order["intent_id"])
        return "NEW"

    def _binding(self, ref, epoch):
        risk = self.decision["payload"]
        order = self.intent["payload"]
        return Attempt(SCOPE, ref, order["idempotency_key"], order["intent_hash"],
                       risk["decision_id"], risk["reservation_id"], self.grant,
                       "attempt1", self.owner, epoch, self.lease_end)

    def _clear_for_risk(self):
        return (getattr(self, "frozen", None) is False
                and hasattr(self, "unknown_since") and self.unknown_since is None
                and isinstance(getattr(self, "owner", None), str) and self.owner.strip() != ""
                and position(self.epoch) and type(self.lease_end) is int and type(self.now) is int)

    def _valid(self, ref, epoch):
        order = self.intent["payload"]
        return (self._clear_for_risk() and ref == order["intent_id"] and position(epoch) and epoch == self.epoch
                and self.now < self.lease_end and self.grant is not None
                and self.intents.get(order["idempotency_key"]) == order
                and self._approved(order) and self._current()
                and self.grant == self.issued == self._issuance()
                and self.grant.valid_from <= self.now < self.grant.expires
                and self.allocations.get(self.decision["payload"]["reservation_id"]) == self.reserved
                and self.reserved == Decimal(self.decision["payload"]["reserved_amount"]))

    def _close_ready(self, ref, cause):
        """Alternative to T2 under the same lock. Uncertain history never releases cash."""
        order = self.intent["payload"]
        risk = self.decision["payload"]
        rid = risk.get("reservation_id")
        if (not self._clear_for_risk() or not self._approved(order)
                or self.intents.get(order["idempotency_key"]) != order or order["intent_id"] != ref
                or self.pending != {ref} or self.outbox != {ref}
                or self.allocations.get(rid) != self.reserved
                or self.reserved != Decimal(risk["reserved_amount"])):
            self.unknown()
            return
        self.pending.remove(ref)
        self.outbox.remove(ref)
        self.releases.add(rid)
        self.reserved = Decimal("0.00")
        self.audit.append((cause, rid))

    def _ready_evidence(self, ref):
        # T1 pins the issuance separately from the two mutable grant projections.
        order = self.trusted[1]["payload"]
        risk = self.trusted[2]["payload"]
        return (self.pending == self.outbox == {ref} and self.intents == {order["idempotency_key"]: order}
                and self.allocations == {risk["reservation_id"]: self.reserved}
                and self.reserved == Decimal(risk["reserved_amount"])
                and self.grant == self.issued and isinstance(self.grant, Grant)
                and getattr(self, "grant_digest", None) == digest(asdict(self.grant))
                and (self.grant.valid_from, self.grant.expires) == self.grant_window
                and hasattr(self, "attempt_digest") and self.attempt_digest is None
                and self.has_callback_evidence()
                and self.watermark == self.revision == 0 and self.audit == []
                and all(getattr(self, name, None) == {} for name in
                        ("delivery_receipts", "callback_links", "events", "messages", "awaiting", "disputes"))
                and all(getattr(self, name, None) == set() for name in
                        ("callback_fills", "unresolved", "absent_disputes", "order_conflicts"))
                and self.cash == 1000 and self.shares == 0)

    def claim_attempt(self, ref, epoch):
        if epoch != self.epoch or self.trusted[1] is None or ref != self.trusted[1]["payload"]["intent_id"]:
            return False
        if getattr(self, "intent", None) != self.trusted[1]:
            self.unknown()
            return False
        # A failed read (None) cannot serve as proof of an empty collection.
        if (not all(type(getattr(self, name, None)) is set for name in
                    ("pending", "outbox", "attempts", "orders", "mapped", "releases"))
                or not all(type(getattr(self, name, None)) is dict for name in
                           ("intents", "allocations", "confirmations", "batches", "fills"))
                or type(getattr(self, "inbox", None)) is not list or type(self.calls) is not int
                or type(getattr(self, "audit", None)) is not list or not hasattr(self, "release_proof")):
            self.unknown()
            return False
        if ref not in self.pending or ref not in self.outbox:
            if (ref in self.pending or (ref in self.outbox and not self.attempts)
                    or (ref in self.attempts - self.mapped and not self._fenced(ref, epoch))
                    or (self.reserved and not self.attempts and not self.releases)):
                self.unknown()
            return False
        if (self.clock_skew != 0 or self.consumed_by is not None or self.attempt is not None
                or self.attempts or self.calls or self.inbox or self.orders or self.mapped
                or self.outcome is not None or self.outcome_at is not None or self.releases
                or self.release_proof is not None or self.fills != {}
                or self.batches != {} or self.confirmations != {}):
            self.unknown()
            return False
        if (not self._clear_for_risk() or self.decision != self.trusted[2]
                or not self._ready_evidence(ref)):
            self.unknown()
            return False
        expires = min(self.intent["payload"]["expires_at"], self.decision["payload"]["expires_at"])
        expired = (self.now >= self.grant.expires
                   or START + timedelta(milliseconds=self.now) >= datetime.fromisoformat(expires))
        if self.revoked is True or expired:
            self._close_ready(ref, "EXPIRED_BEFORE_CLAIM" if expired else "REVOKED_BEFORE_CLAIM")
            return False
        if not self._valid(ref, epoch):
            return False
        self.attempt = self._binding(ref, epoch)
        self.attempt_digest = digest(asdict(self.attempt))
        self.consumed_by = self.attempt.attempt_id
        self.pending.remove(ref)
        self.attempts.add(ref)
        return True

    def _terminal_evidence(self, ticket):
        """Check the original claim inside the same model step as the terminal write."""
        try:
            if not isinstance(ticket, Attempt) or ticket != self.attempt:
                return False
            self.check_before_write()
            if type(self.inbox) is not list or type(self.frozen) is not bool:
                return False
            if self.unknown_since is not None and (not self.frozen or type(self.unknown_since) is not int):
                return False
            # An interrupted pre-H3 intake is allowed but cannot attest acceptance.
            for sequence, delivery in enumerate(self.inbox, len(self.delivery_receipts) + 1):
                delivery.verify(sequence, self)
            return True
        except (KeyError, TypeError, ValueError, IndexError, AttributeError, ArithmeticError):
            return False

    def _fenced(self, ref, epoch):
        return (self._terminal_evidence(self.attempt) and self._valid(ref, epoch)
                and self.attempt == self._binding(ref, epoch))

    def unknown(self):
        self.frozen = True
        if getattr(self, "unknown_since", None) is None:
            self.unknown_since = self.now
        if (type(self.unknown_since) is not int or type(self.now) is not int
                or self.now - self.unknown_since >= POLICY["unknown_review_after_ms"]):
            return "NEEDS_REVIEW"
        return "UNKNOWN"

    def dispatch(self, ticket):
        # Only the successful T2 transition gets one dispatch opportunity.
        if self.calls or getattr(self, "frozen", None) is True or ticket is None:
            return "NO_DISPATCH"
        if (not isinstance(ticket, Attempt) or ticket != self.attempt
                or not self._fenced(ticket.ref, ticket.epoch) or self.outcome is not None):
            return self.unknown()
        return self.gateway(ticket.ref, ticket.epoch, ticket)

    def gateway(self, ref, epoch, ticket=None):
        """Direct H3 fault injections count even when rejected. Normal path uses dispatch."""
        self.calls += 1
        if self.attempt is None and self.attempts == set():
            return "NO_ATTEMPT"
        if self.outcome == ("SEALED_UNACCEPTED", ticket) and self._terminal_evidence(ticket):
            return "SEALED_UNACCEPTED"
        if ticket != self.attempt or not self._fenced(ref, epoch):
            self.unknown()
            return "STALE_FENCE"
        if self.outcome:
            return "DUPLICATE"
        self.outcome = ("ACCEPTED", self.attempt)
        self.outcome_at = ACCEPT_POSITION
        self.orders.add(ref)
        return "RECORDED"

    def seal(self, ticket, *, authorized):
        if authorized is not True:
            return False
        # Sealing can close a frozen attempt. It never authorizes new exposure.
        if not self._terminal_evidence(ticket):
            self.unknown()
            return False
        if self.outcome is not None:
            return False
        self.outcome = ("SEALED_UNACCEPTED", ticket)
        self.outcome_at = SEAL_POSITION
        self.unknown()
        return True

    def _linked(self, *, require_mapping=True):
        """Historical acceptance remains evidence after revocation."""
        t = self.attempt
        return (t is not None and self.outcome == ("ACCEPTED", t)
                and t.ref in self.orders and (not require_mapping or t.ref in self.mapped)
                and t.grant == self.grant == self.issued and self.consumed_by == t.attempt_id
                and self.intents.get(t.key) == self.trusted[1]["payload"]
                and digest(self.trusted[2]) == t.grant.decision_hash)

    def check_before_write(self):
        """Validate committed facts before either path stages aliases, fills or releases."""
        first = callback_bounds(self)
        ticket = self.attempt
        if ticket is None:
            # A pristine account may record unbound notices, never effective trade keys.
            if (self.attempts == self.orders == self.mapped == self.releases == set()
                    and self.pending == self.outbox == set() and self.intents == self.allocations == {}
                    and self.consumed_by is None and self.grant is self.issued is None
                    and self.grant_digest is self.attempt_digest is self.release_proof is None
                    and self.outcome is self.outcome_at is None and not self.calls
                    and self.fills == self.batches == self.confirmations == {}
                    and self.cash == 1000 and self.shares == self.reserved == 0
                    and not any(row[0] == "RELEASE" for row in self.audit)):
                return first, False
            raise Hold("MISSING_ATTEMPT")
        if (not isinstance(ticket, Attempt) or ticket.scope != SCOPE
                or self.attempt_digest != digest(asdict(ticket))
                or self.grant_digest != digest(asdict(ticket.grant))
                or ticket.grant != self.grant or self.grant != self.issued
                or self.consumed_by != ticket.attempt_id or self.pending != set()
                or type(self.calls) is not int or self.calls < 0
                or (self.outcome is not None and not position(self.outcome_at))
                or self.attempts != {ticket.ref} or self.outbox != {ticket.ref}
                or type(self.orders) is not set or type(self.mapped) is not set):
            raise Hold("INVALID_ATTEMPT")
        order = self.trusted[1]["payload"]
        if (self.intents != {ticket.key: order} or self.intent != self.trusted[1]
                or self.decision != self.trusted[2] or ticket.order_hash != order["intent_hash"]
                or ticket.reservation_id != self.trusted[2]["payload"]["reservation_id"]):
            raise Hold("INVALID_INTENT")
        if self.outcome == ("ACCEPTED", ticket):
            if (self.outcome_at != ACCEPT_POSITION or self.orders != {ticket.ref} or not self.mapped <= self.orders
                    or not self._linked(require_mapping=False) or self.calls < 1
                    or (not self.mapped and (self.events or self.confirmations or self.fills))):
                raise Hold("INVALID_ACCEPTANCE")
        elif self.outcome == ("SEALED_UNACCEPTED", ticket):
            if self.outcome_at != SEAL_POSITION or self.orders or self.mapped or self.fills:
                raise Hold("INVALID_SEAL")
        elif (self.outcome is not None or self.outcome_at is not None or self.orders
              or self.mapped or self.fills or self.confirmations):
            raise Hold("INVALID_OUTCOME")
        released = previously_released(self, order)
        check_balances(self, order, released)
        return first, released

    def _book(self, row):
        """Called inside T4 only. Snapshot rows do not create fictitious E or M keys."""
        key = row["source"], row["execution_id"]
        if key in self.fills:
            return "DUPLICATE" if row == self.fills[key] else "EXECUTION_CONFLICT"
        order = self.intents[self.attempt.key]
        qty, price = int(row["qty_delta"]), Decimal(row["price"])
        leaves = int(order["qty"]) - self.shares
        limit = Decimal(order["limit_price"])
        if (self.releases or qty > leaves or price > limit or self.reserved != leaves * limit
                or self.allocations.get(self.attempt.reservation_id) != int(order["qty"]) * limit
                or self.shares != sum(int(x["qty_delta"]) for x in self.fills.values())):
            return "QUARANTINE"
        self.fills[key] = row.copy()
        self.batches[key] = (qty * price, -qty * price)
        self.cash -= qty * price
        self.shares += qty
        self.reserved -= qty * limit
        return "BOOKED"

    def _consume(self, event, accepted, mapped):
        if not bound_report(event, accepted, self.trusted):
            return "QUARANTINE"
        p = event["payload"]
        if not mapped:
            if p["event_kind"] == "FILL":
                self._hold_fill(event)
            return "QUARANTINE"
        e, m = event["event_id"], (p["source"], p["report_id"])
        message = message_body(p)
        if alias_conflict(event, self.events, self.messages):
            if p["event_kind"] == "FILL":
                self._dispute(event)
            else:
                self.order_conflicts.add(len(self.audit) + 1)
            return "QUARANTINE"
        if p["event_kind"] == "FILL":
            key = p["source"], p["execution_id"]
            if key not in self.fills and (self.unresolved or self.awaiting or self.order_conflicts):
                self._hold_fill(event)
                return "QUARANTINE"
            result = self._book(economics(p))
            if result == "EXECUTION_CONFLICT":
                self._dispute(event)
            if result not in ("BOOKED", "DUPLICATE"):
                return result
            if result == "BOOKED":
                self.callback_fills.add(p["execution_id"])
        elif p["event_kind"] == "STATUS":
            result = "STATUS"
        else:
            return "QUARANTINE"
        self.events[e] = event
        self.messages[m] = message
        return result

    def _hold_fill(self, event):
        p = event["payload"]
        self.awaiting.setdefault((p["source"], p["execution_id"]), economics(p))

    def _dispute(self, event):
        p = event["payload"]
        x = p["execution_id"]
        self.unresolved.add(x)
        self.disputes.setdefault(x, economics(p))

    def unsupported_assignment(self, event, *, source):
        """Synthetic raw notice only. Never convert an assignment into a trade."""
        if ((event.get("environment"), event.get("account"), source) != SCOPE[:3]
                or event.get("account_id", SCOPE[1]) != SCOPE[1]
                or event.get("source", source) != source):
            return "QUARANTINE"
        original = event.get("event_id")
        fingerprint = digest(event)
        self.frozen = True
        if not isinstance(original, str) or not original:
            self.audit.append(("ASSIGNMENT_ID_MISSING", fingerprint))
            return "QUARANTINE"
        key = (*SCOPE[:3], original)
        if key not in self.assignments:
            self.assignments[key] = fingerprint
            self.alarms.add(("UNSUPPORTED_ASSIGNMENT", key))
            reason = "UNSUPPORTED_ASSIGNMENT"
        elif self.assignments[key] == fingerprint:
            reason = "DUPLICATE"
        else:
            reason = "ASSIGNMENT_CONFLICT"
            self.alarms.add((reason, key))
        self.audit.append((reason, key, fingerprint))
        return "QUARANTINE"

    def fill(self, event, *, abort=False):
        """Authenticated local stream, full envelope only. H5 leaves the oldest delivery pending."""
        if isinstance(event, dict) and "assigned_contracts" in event and "payload" not in event:
            return self.unsupported_assignment(event, source=SCOPE[2])
        if (not isinstance(event, dict) or not isinstance(event.get("payload"), dict)
                or (event.get("environment"), event.get("account_id"),
                    event["payload"].get("source")) != SCOPE[:3]):
            return "QUARANTINE"  # Separate intake log outside the simulated account.
        if type(getattr(self, "inbox", None)) is not list:
            self.unknown()
            return "QUARANTINE"
        # Read acceptance and mapping once, never from the post-restart projection.
        try:
            accepted = self.attempt if self._linked(require_mapping=False) else None
            mapped = accepted is not None and accepted.ref in self.mapped
            sequence = len(self.delivery_receipts) + len(self.inbox) + 1
            pending = PendingDelivery(event, sequence, accepted, mapped)
        except (KeyError, TypeError, AttributeError):
            # No trustworthy intake binding. Keep the raw envelope for manual recovery.
            pending = deepcopy(event)
        self.inbox.append(pending)
        while self.inbox:
            # Preserve the queued envelope even if an earlier transaction is unreadable.
            try:
                self.check_before_write()
                fact = self.inbox[0].verify(len(self.delivery_receipts) + 1, self)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError, ArithmeticError):
                self.unknown()
                return "QUARANTINE"
            ordinal = len(self.audit) + 1
            tx = deepcopy(self)
            item = dict(tx.inbox.pop(0))
            accepted, mapped = fact.accepted, fact.mapped
            result = tx._consume(item, accepted, mapped)
            if result in ("QUARANTINE", "EXECUTION_CONFLICT"):
                tx.frozen = True
                tx.revision += 1
            receipt = DeliveryReceipt.capture(ordinal, tx.revision, accepted, mapped, item, result)
            tx.delivery_receipts[ordinal] = receipt
            if receipt.needs_link(item, result, tx.trusted):
                link = CallbackLink.capture(ordinal, tx.revision, item)
                tx.callback_links[ordinal] = link
                tx.audit.append((item, result, link))
            else:
                tx.audit.append((item, result))
            if abort:
                raise RuntimeError("H5 before commit")
            self.__dict__.update(tx.__dict__)
        return result

    def has_callback_evidence(self):
        return (type(getattr(self, "callback_proof_version", None)) is int
                and self.callback_proof_version == CALLBACK_PROOF_VERSION
                and isinstance(getattr(self, "delivery_receipts", None), dict)
                and isinstance(getattr(self, "callback_links", None), dict))
