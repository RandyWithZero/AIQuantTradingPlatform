"""One in-memory source per consumed synthetic attempt. No transport or ledger."""

from copy import copy
from dataclasses import dataclass
from hashlib import sha256
from threading import Lock

from .evidence import DOMAIN, Config, Grant, Order, Review, encode, identifier, instant, require


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Source bytes in sequence order, including the first response if one exists."""

    order: Order
    events: tuple[bytes, ...]
    position_shares: int


class Gateway:
    def __init__(self, config: Config, order: Order, grant: Grant, review: Review, resolve,
                 *, fault=None):
        require(type(config) is Config, "CONFIG_UNSAFE")
        config.check()
        require(type(order) is Order and type(grant) is Grant and callable(resolve), "INPUT_MISSING")
        require(fault is None or type(fault) is str and fault in ("LOSE_ACK", "REJECT"),
                "INVALID_FAULT")
        grant.check(order)
        original = order.screen_at(config.route, grant.valid_from)
        self._route = config.route
        self._order = order
        self._grant = grant
        self._resolve = resolve
        self._fault = fault
        self._lock = Lock()
        self._connected = True
        self._fenced = False
        self._now = grant.valid_from
        self._events = ()
        self._fills = {}
        self._filled = 0
        self._state = None
        self._binding = original["binding"]
        self._identity = dict(
            environment=DOMAIN[0], account_id=DOMAIN[1], source="SIM-02",
            contract_id=config.route, trace_id=original["trace_id"],
            market_ref=original["stages"]["ExecutionReport"], binding=self._binding,
            order_ref=order.ref, order_id=grant.digest(), attempt_id=grant.attempt_id,
            authorization_id=grant.authorization_id, order_digest=grant.order_digest,
            quote_digest=sha256(order.raw).hexdigest(),
        )
        self._install(review)

    def _stage(self):
        """Private SIM-03 write buffer for an already decided gateway.

        Events are immutable tuples of bytes. Post-decision operations update
        scalars and the fill index, never the identity or contract binding.
        """
        with self._lock:
            require(self._events, "NOT_DECIDED")
            staged = copy(self)
            staged._lock = Lock()
            staged._fills = self._fills.copy()
            return staged

    def _authorize(self, session, action):
        # Trusted, read-only resolver returns (environment, account, route, principal, actions).
        access = self._resolve(session)
        if not (type(access) is tuple and len(access) == 5
                and all(identifier(item) for item in access[:4])
                and access[:3] == (*DOMAIN, self._route)
                and type(access[4]) is frozenset and action in access[4]
                and (action != "submit" or access[3] == self._grant.owner)):
            raise PermissionError("FORBIDDEN")

    def _bound(self, ref):
        require(identifier(ref) and ref == self._order.ref, "REF_MISMATCH")

    def _online(self):
        if not self._connected:
            raise ConnectionError("DISCONNECTED")

    def _install(self, review):
        # Even a failed refresh permanently invalidates a still-unused attempt.
        self._clock_valid = False
        try:
            require(type(review) is Review, "PROOF_INVALID")
            require(instant(review.now) >= instant(self._now), "CLOCK_REGRESSED")
            self._now = review.now
            self._clock_valid = True
            review.check(self._grant)
            self._order.screen_at(self._route, review.now)
            self._review = review
        except Exception:
            self._fenced = True
            raise

    def refresh(self, session, review):
        with self._lock:
            self._authorize(session, "control")
            self._install(review)

    def reconnect(self, session):
        """Restore read/cancel connectivity only. No submission or proof renewal."""
        with self._lock:
            self._authorize(session, "control")
            self._connected = True

    def _check(self, session, order):
        self._authorize(session, "submit")
        self._online()
        require(type(order) is Order and order.digest() == self._grant.order_digest
                and order == self._order, "INTENT_CONFLICT")
        if self._events:
            return
        require(not self._fenced, "FENCED")
        self._install(self._review)

    def preflight(self, session, order):
        with self._lock:
            self._check(session, order)
            require(not self._events, "ALREADY_DECIDED")

    def _event(self, status, **payload):
        require(self._clock_valid, "CLOCK_UNTRUSTED")
        seq = len(self._events) + 1
        identity = [self._identity["order_id"], seq]
        return encode(dict(self._identity, sequence=seq, occurred_at=self._now,
                           callback_id=sha256(encode(identity)).hexdigest(),
                           kind="FILL" if "execution_id" in payload else "STATUS",
                           status=status, **payload))

    def submit(self, session, order):
        with self._lock:
            self._check(session, order)
            if self._events:
                return self._events[0]
            status = "SIM_REJECT" if self._fault == "REJECT" else "ACK"
            response = self._event(status)
            self._events = (response,)
            self._state = status
            if self._fault == "LOSE_ACK":
                self._connected = False
                raise TimeoutError("ACK_LOST")
            return response

    def match(self, session, ref, execution_id, qty, price_minor):
        """Trusted source injection may precede client reconnect. Quantities are shares."""
        with self._lock:
            self._authorize(session, "control")
            self._bound(ref)
            require(identifier(execution_id), "EXECUTION_INVALID")
            require(type(qty) is int and qty > 0 and qty % self._binding["qty_step"] == 0,
                    "QUANTITY_INVALID")
            require(type(price_minor) is int and 0 < price_minor <= self._order.price_minor
                    and price_minor % self._binding["tick_minor"] == 0, "PRICE_INVALID")
            previous = self._fills.get(execution_id)
            if previous:
                require(previous[:2] == (qty, price_minor), "EXECUTION_CONFLICT")
                return previous[2]
            require(self._state in ("ACK", "PARTIAL", "CANCEL_PENDING"), "NOT_OPEN")
            require(self._filled + qty <= self._order.qty, "OVERFILL")
            self._order.screen_at(self._route, self._now)
            status = "FILLED" if self._filled + qty == self._order.qty else "PARTIAL"
            event = self._event(status, execution_id=execution_id, qty_delta=qty,
                                lots=qty // self._binding["lot_size"], price_minor=price_minor,
                                gross_minor=qty * price_minor)
            self._events += (event,)
            self._fills[execution_id] = (qty, price_minor, event)
            self._filled += qty
            if self._state != "CANCEL_PENDING" or status == "FILLED":
                self._state = status
            return event

    def cancel(self, session, ref):
        with self._lock:
            self._authorize(session, "cancel")
            self._bound(ref)
            self._online()
            if self._state == "CANCEL_PENDING":
                return self._cancel_request
            require(self._state in ("ACK", "PARTIAL"), "NOT_OPEN")
            self._cancel_request = self._event("CANCEL_PENDING")
            self._events += (self._cancel_request,)
            self._state = "CANCEL_PENDING"
            return self._cancel_request

    def confirm_cancel(self, session, ref):
        with self._lock:
            self._authorize(session, "control")
            self._bound(ref)
            if self._state == "CANCELLED":
                return self._events[-1]
            require(self._state == "CANCEL_PENDING", "NOT_PENDING")
            event = self._event("CANCELLED")
            self._events += (event,)
            self._state = "CANCELLED"
            return event

    def _snapshot(self, session, ref):
        self._authorize(session, "read")
        self._bound(ref)
        self._online()
        if not self._events:
            return None
        return Snapshot(self._order, self._events, self._filled)

    def query(self, session, ref):
        with self._lock:
            return self._snapshot(session, ref)

    def complete(self, session, ref, snapshot):
        """Only an exact, nonempty current prefix can match this source."""
        with self._lock:
            current = self._snapshot(session, ref)
            if current is None or type(snapshot) is not Snapshot or type(snapshot.order) is not Order:
                return False
            try:
                digest = snapshot.order.digest()
            except ValueError:
                return False
            return (digest == self._grant.order_digest and type(snapshot.position_shares) is int
                    and type(snapshot.events) is tuple and all(type(e) is bytes for e in snapshot.events)
                    and snapshot == current)

    def replay(self, session, ref, sequences):
        with self._lock:
            current = self._snapshot(session, ref)
            require(current is not None and type(sequences) is tuple
                    and all(type(i) is int and 1 <= i <= len(current.events) for i in sequences),
                    "SEQUENCE_INVALID")
            return tuple(current.events[i - 1] for i in sequences)
