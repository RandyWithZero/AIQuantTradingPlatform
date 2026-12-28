"""One process, one synthetic account, one consumed T2 attempt. No transport."""

import json
from dataclasses import asdict, dataclass, replace
from threading import Lock

from backend.core.contracts import SOURCE, cents, decode, digest
from .evidence import Attempt, Config, DOMAIN, Local, Origin, Review, integer, require, timestamp
from .proof import QUERY, Snapshot, packet, project, record, transmit


@dataclass(frozen=True)
class Callback:
    callback_id: str
    position: int
    raw: bytes


@dataclass(frozen=True)
class Outcome:
    state: str
    ref: str
    position: int
    order_id: str | None
    response: Callback | None


@dataclass(frozen=True)
class _Journal:
    records: tuple = ()
    events: tuple = ()
    outcome: Outcome | None = None
    cancelling: bool = False

    def append(self, kind, identity, content):
        row = record(len(self.records) + 1, kind, identity, content)
        return replace(self, records=(*self.records, row))

    def fingerprint(self):
        return digest([self.records, [(e.callback_id, e.position, e.raw.decode()) for e in self.events],
                       self.cancelling])


def _authorize(resolve, session, action, owner=None):
    access = resolve(session)
    if not (type(access) is tuple and len(access) == 3 and access[0] == DOMAIN
            and type(access[1]) is frozenset and action in access[1]
            and type(access[2]) is str and access[2].strip()
            and (action != "submit" or access[2] == owner)):
        raise PermissionError("FORBIDDEN")


class Gateway:
    """The resolver returns (domain, frozenset of actions, principal) or None."""

    def __init__(self, config: Config, origin: Origin, local: Local, review: Review,
                 resolve, *, fault=None, source_dir=None):
        require(type(config) is Config, "CONFIG_UNSAFE")
        config.check()
        require(type(origin) is Origin and callable(resolve))
        require(fault in (None, "BEFORE_ACCEPT", "LOSE_ACK", "REJECT"), "INVALID_FAULT")
        self._intent, self._decision = origin.bind()
        self._origin = origin
        self._ticket = origin.attempt
        self._quantity = int(self._intent["payload"]["qty"])
        self._limit = cents(self._intent["payload"]["limit_price"])
        self._resolve = resolve
        self._lock = Lock()
        self._journal = _Journal()
        self._anchor = self._journal.fingerprint()
        self._fault = fault
        self._calls = []
        self._fence_reason = None
        self._high = {}
        self._install(local, review)
        self._source = None
        self._observe_entry = None
        if source_dir is not None:
            from .ready import Registration, _ReadyWriter
            from .source import _Writer
            self._check_local()
            if type(source_dir) is Registration:
                self._source = _ReadyWriter(source_dir, origin)
                self._observe_entry = self._source.enter
            else:
                self._source = _Writer(source_dir, origin)

    def _authorize(self, session, action):
        _authorize(self._resolve, session, action, self._ticket.owner)

    def _fence(self, reason):
        # One consumed attempt per instance. Recovery cannot clear its first refusal.
        if self._fence_reason is None:
            self._fence_reason = reason

    def fence_reason(self, session):
        """First persistent block on new acceptance, independent of H3's outcome."""
        with self._lock:
            self._authorize(session, "read")
            return self._fence_reason

    def _install(self, local, review):
        if type(review) is Review:
            # Retain each readable high-water mark even if another field regresses.
            regressed = False
            for key in ("now", "epoch", "risk_version"):
                value = getattr(review, key)
                if integer(value):
                    if value < self._high.get(key, 0):
                        regressed = True
                    else:
                        self._high[key] = value
            require(not regressed, "FENCE_REGRESSED")
        self._local = local
        self._review = review
        try:
            self._check_local()
        except ValueError:
            self._fence("CONTEXT_MISMATCH")
        if type(review) is not Review or not review.valid_for(self._origin, self._decision):
            self._fence("FENCED")

    def refresh(self, session, local, review):
        """Trusted harness publishes lease, connectivity and risk changes under the H3 lock."""
        with self._lock:
            self._authorize(session, "control")
            try:
                self._install(local, review)
            except Exception as error:
                # Fail closed before releasing the H3 lock. Never expose input data.
                code = error.args[0] if type(error) is ValueError and len(error.args) == 1 else None
                if type(code) is str and code in ("CLOCK_UNTRUSTED", "FENCE_REGRESSED"):
                    self._fence(code)
                else:
                    self._fence("REVIEW_ERROR")
                raise

    def _connected(self):
        if type(self._review) is not Review or self._review.connected is not True:
            raise ConnectionError("DISCONNECTED")

    def _check(self):
        j = self._journal
        if self._source is not None:
            self._source.check(j)
        require(j.fingerprint() == self._anchor)
        if not j.outcome:
            require(not j.records and not j.events and not j.cancelling)
        else:
            o = j.outcome
            accepted = o.state == "ACCEPTED"
            require(o.state in ("ACCEPTED", "SEALED_UNACCEPTED")
                    and o.position == (7 if accepted else 2) and o.ref == self._ticket.ref
                    and o.order_id == ("O1" if accepted else None)
                    and o.response == (j.events[0] if accepted else None)
                    and j.records[o.position - 1] == record(o.position, "OUTCOME", o.ref,
                        dict(state=o.state, binding=asdict(self._ticket))))

    def _commit(self, journal):
        anchor = journal.fingerprint()
        if self._source is not None:
            # Still under the instance lock. Never expose an uncommitted ACK or fill.
            self._source.append(self._journal, journal)
        self._anchor = anchor
        self._journal = journal

    def _bound(self, ticket):
        self._check()
        require(type(ticket) is Attempt and ticket == self._ticket
                and digest(asdict(ticket)) == self._origin.attempt_digest, "INTENT_CONFLICT")
        self._check_local()

    def _check_local(self):
        require(type(self._local) is Local)
        accepted = self._journal.outcome is not None and self._journal.outcome.state == "ACCEPTED"
        self._local.check(self._origin, self._decision, accepted)

    def _eligible(self):
        self._connected()
        require(self._fence_reason is None and self._review.valid_for(self._origin, self._decision), "FENCED")

    def preflight(self, session, ticket):
        """OMS may check immediately before calling. H3 must repeat the check."""
        with self._lock:
            self._authorize(session, "submit")
            self._bound(ticket)
            require(self._journal.outcome is None, "ALREADY_DECIDED")
            self._eligible()

    def _callback(self, journal, **payload):
        seq = len(journal.events) + 1
        ref = self._ticket.ref
        when = timestamp(self._review.now)
        identity = (self._origin.generation, self._origin.attempt_digest, seq)

        def uid(kind):
            # Deterministic synthetic identifiers with the v1 UUID shape.
            h = digest((identity, kind))
            return f"{h[:8]}-{h[8:12]}-4{h[13:16]}-8{h[17:20]}-{h[20:32]}"

        event = dict(self._decision, event_type="ExecutionReport", event_id=uid("event"),
                     causation_id=self._decision["event_id"], occurred_at=when, recorded_at=when,
                     payload=dict(payload, report_id=uid("report"), intent_id=ref, client_order_ref=ref,
                                  source=SOURCE, source_sequence=str(seq)))
        raw = json.dumps(event, sort_keys=True, separators=(",", ":")).encode()
        decode(raw, "ExecutionReport")
        callback = Callback(uid("callback"), len(journal.records), raw)
        return replace(journal, events=(*journal.events, callback))

    def _status(self, journal, status, **fields):
        if status in ("FILLED", "CANCELLED", "EXPIRED", "REJECTED"):
            journal = journal.append("STATUS", "O1", dict(status=status, binding=asdict(self._ticket)))
            journal = replace(journal, cancelling=False)
        return self._callback(journal, event_kind="STATUS", status=status, **fields)

    def _decide(self, state):
        # Preserve the reviewed v2 fixture positions. Markers have no economic effect.
        accepted = state == "ACCEPTED"
        pos = 7 if accepted else 2
        j = self._journal
        for i in range(1, pos):
            j = j.append("MARKER", f"marker-{i}", None)
        j = j.append("OUTCOME", self._ticket.ref, dict(state=state, binding=asdict(self._ticket)))
        if accepted:
            if self._fault == "REJECT":
                j = self._status(j, "REJECTED", reason_code="SIM_REJECT")
            else:
                j = self._status(j, "ACK")
        outcome = Outcome(state, self._ticket.ref, pos, "O1" if accepted else None,
                          j.events[0] if accepted else None)
        self._commit(replace(j, outcome=outcome))
        return outcome

    def _record_pending(self):
        """Only the opt-in S14 gateway persists a pending attempt."""

    def submit(self, session, ticket):
        if self._observe_entry is not None:
            self._observe_entry()
        with self._lock:
            self._calls.append("ENTERED")
            try:
                self._authorize(session, "submit")
                self._bound(ticket)
                self._connected()
                if self._journal.outcome:
                    require(self._journal.outcome.state == "ACCEPTED", "SEALED_UNACCEPTED")
                    self._calls[-1] = "REPLAY"
                    return self._journal.outcome
                self._eligible()
                if self._fault == "BEFORE_ACCEPT":
                    self._fence("UNKNOWN")
                    self._record_pending()
                    raise TimeoutError("UNKNOWN")
                result = self._decide("ACCEPTED")
                if self._fault == "LOSE_ACK":
                    self._install(self._local, replace(self._review, connected=False))
                    raise TimeoutError("ACK_LOST")
                self._calls[-1] = "ACCEPTED"
                return result
            except (ValueError, PermissionError, ConnectionError, TimeoutError) as error:
                self._calls[-1] = str(error)
                raise

    def seal(self, session, ticket):
        with self._lock:
            self._authorize(session, "seal")
            self._bound(ticket)
            if self._journal.outcome:
                require(self._journal.outcome.state == "SEALED_UNACCEPTED", "ALREADY_ACCEPTED")
                return self._journal.outcome
            return self._decide("SEALED_UNACCEPTED")

    def counters(self, session):
        with self._lock:
            self._authorize(session, "read")
            self._check()
            outcome = self._journal.outcome
            return dict(C=len(self._calls), S=int(bool(outcome and outcome.state == "ACCEPTED")),
                        calls=tuple(self._calls))

    def _lookup(self, ref):
        self._connected()
        self._check()
        if ref == self._ticket.ref:
            return self._journal.outcome
        return None

    def lookup(self, session, ref):
        with self._lock:
            self._authorize(session, "read")
            return self._lookup(ref)

    def _order(self, ref):
        self._check()
        require(type(self._review) is Review, "CLOCK_UNTRUSTED")
        require(ref == self._ticket.ref and self._journal.outcome is not None
                and self._journal.outcome.state == "ACCEPTED", "NO_ORDER")
        return project(self._journal.records, self._quantity)["orders"][0]

    def match(self, session, ref, execution_id, qty, price):
        """Commit a source match. The synthetic venue can fill during a client outage."""
        with self._lock:
            self._authorize(session, "control")
            order = self._order(ref)
            require(type(execution_id) is str and integer(qty, 1)
                    and type(price) is str and 0 < cents(price) <= self._limit, "INVALID_MATCH")
            j = self._journal
            for cb in j.events:
                p = json.loads(cb.raw)["payload"]
                if p.get("execution_id") == execution_id:
                    require((p["qty_delta"], p["price"]) == (str(qty), price), "EXECUTION_CONFLICT")
                    return cb
            require(order["status"] == "OPEN" and qty <= order["leaves"], "LIMIT_EXCEEDED")
            fields = dict(event_kind="FILL", execution_id=execution_id, qty_delta=str(qty),
                          price=price, fee="0.00", currency="USD", instrument_id="SYNTH",
                          security_type="STOCK", side="BUY", qty_unit="SHARE")
            pos = len(j.records) + 1
            economics = dict(fields, source=SOURCE, intent_id=ref, client_order_ref=ref)
            item = dict(match=f"match-{pos}", position=pos, order="O1",
                        binding=asdict(self._ticket), economics=economics)
            j = self._callback(j.append("MATCH", item["match"], item), **fields)
            fill = j.events[-1]
            if qty == order["leaves"]:
                j = self._status(j, "FILLED")
            elif not j.cancelling:
                j = self._status(j, "PARTIAL")
            self._commit(j)
            return fill

    def cancel(self, session, ref):
        with self._lock:
            self._authorize(session, "cancel")
            self._connected()
            order = self._order(ref)
            j = self._journal
            if order["status"] != "OPEN":
                return order["status"]
            if not j.cancelling:
                self._commit(self._status(replace(j, cancelling=True), "CANCEL_PENDING"))
            return "CANCEL_PENDING"

    def finish(self, session, ref, status):
        with self._lock:
            self._authorize(session, "control")
            order = self._order(ref)
            if order["status"] != "OPEN":
                return order["status"]
            require(status == "EXPIRED" or (status == "CANCELLED" and self._journal.cancelling),
                    "INVALID_TRANSITION")
            self._commit(self._status(self._journal, status))
            return status

    def replay(self, session, ref, sequences=None):
        with self._lock:
            self._authorize(session, "read")
            self._connected()
            self._order(ref)
            events = self._journal.events
            if sequences is None:
                return events
            require(type(sequences) is tuple and all(integer(i, 1) and i <= len(events)
                                                     for i in sequences), "INVALID_SEQUENCE")
            return tuple(events[i - 1] for i in sequences)

    def verify_callback(self, session, ref, callback):
        """Only a previously committed full envelope can be a source callback."""
        with self._lock:
            self._authorize(session, "read")
            self._connected()
            self._order(ref)
            require(type(callback) is Callback and type(callback.raw) is bytes
                    and integer(callback.position, 1), "INVALID_CALLBACK")
            event = decode(callback.raw, "ExecutionReport")
            require(callback in self._journal.events, "UNBOUND_CALLBACK")
            return event

    def query(self, session, ref, revision, *, timeout=False, omit_page=None, omit_position=None):
        with self._lock:
            self._authorize(session, "read")
            if timeout:
                raise TimeoutError("H7_TIMEOUT")
            if not self._lookup(ref):
                return None
            require(integer(revision), "INVALID_REVISION")
            j = self._journal
            for row in reversed(j.records):
                if row["kind"] == "BARRIER":
                    require(revision >= row["content"]["revision"], "REVISION_REGRESSED")
                    break
            j = j.append("BARRIER", f"barrier-{len(j.records) + 1}",
                         dict(revision=revision, binding=asdict(self._ticket), query=QUERY))
            result = transmit(packet(j.records, self._quantity),
                              omit_page=omit_page, omit_position=omit_position)
            self._commit(j)
            return result

    def reread(self, session, ref, watermark):
        """Read an existing committed barrier without advancing the journal."""
        with self._lock:
            self._authorize(session, "read")
            if not self._lookup(ref):
                return None
            rows = self._journal.records
            require(integer(watermark, 1) and watermark <= len(rows)
                    and rows[watermark - 1]["kind"] == "BARRIER", "INVALID_BARRIER")
            return transmit(packet(rows[:watermark], self._quantity), omit_page=None, omit_position=None)

    def complete(self, session, ref, snapshot: Snapshot, revision):
        """Compare a transport copy to a fresh projection of the locked current cut."""
        with self._lock:
            self._authorize(session, "read")
            if not self._lookup(ref) or type(snapshot) is not Snapshot or not integer(revision):
                return False
            rows = self._journal.records
            if rows[-1]["kind"] != "BARRIER" or rows[-1]["content"]["revision"] != revision:
                return False
            expected = packet(rows, self._quantity)
            try:
                return digest(asdict(snapshot)) == digest(asdict(expected))
            except (ValueError, TypeError, RecursionError):
                return False
