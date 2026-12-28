"""Single-order synthetic trial. The only submit call is private to the T2 winner."""

from contextlib import ExitStack
from copy import deepcopy
from dataclasses import asdict
from functools import wraps
from uuid import uuid4

from psycopg import InterfaceError, OperationalError

from backend.data.outbox import SCOPE, digest
from backend.risk.dispatch import Attempt, Fence, Lease

from .market import (Approval, Observation, Request, check_lease, elapsed, identifier, instant, recheck,
                     require, validate)
from .proof import Terminal, acceptance, callback_bounds, verify_append, verify_cut
from .store import locked

_BAD = (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError,
        PermissionError, ConnectionError, TimeoutError)


class _OtherOrder(Exception):
    """Leave the other order's audit prefix untouched on admission failure."""


def _request(original):
    r = original["request"]
    return Request(r["route"], r["intent_id"], r["key"], r["expires_at"], r["quote"].encode())


def _binding(original):
    r, a = original["request"], original["approval"]
    return dict(environment=r["environment"], account_id=r["account_id"], route=r["route"],
                intent_id=r["intent_id"], ref=r["intent_id"], authorization_id=a["authorization_id"],
                reservation_id=a["reservation_id"], binding_hash=digest(original))


def _paired(tx):
    original = tx.get("origin")
    if original is None:
        return not tx.get("receipt") and not tx.get("work")
    binding = _binding(original)
    if tx.get("outbox") != binding:
        return False
    if tx.state["status"] == "PENDING":
        return tx.get("receipt") is None and tx.get("work") is None
    return tx.get("receipt") == tx.get("work") == binding


def _clock(tx, now):
    instant(now)
    require(tx.state["last_time"] is None or now >= tx.state["last_time"], "CLOCK_REGRESSED")
    tx.state["last_time"] = now


def _attempt(tx):
    row = tx.get("attempt")
    if row is None:
        require(tx.get("consumption") is None, "UNBOUND_CONSUMPTION")
        return None
    value = row["value"]
    require(digest(value) == row["hash"] and value["binding_hash"] == digest(tx.get("origin"))
            and tx.get("consumption") == dict(authorization_id=tx.get("work")["authorization_id"],
                                              consumed_by=value["attempt_id"]), "ATTEMPT_MISMATCH")
    return Attempt(**dict(value, lease=Lease(**value["lease"])))


def _ticket(tx):
    a = _attempt(tx)
    require(a is not None, "NO_ATTEMPT")
    return dict(tx.get("work"), attempt=asdict(a), instance=tx.get("attempt")["instance"],
                generation=tx.get("origin")["approval"]["generation"])


def _release(tx, amount, reason, watermark):
    if tx.get("release") is None and amount:
        tx.add("release", dict(reservation_id=tx.get("work")["reservation_id"],
                               amount_minor=amount, reason=reason, watermark=watermark))
    tx.state["reserved"] = 0


def _resolve_disconnect(operation):
    """The write may have committed. Reopen the SAME lab and inspect, never repeat."""
    @wraps(operation)
    def run(self, *args, **kwargs):
        try:
            return operation(self, *args, **kwargs)
        except (InterfaceError, OperationalError):
            with self.reconnect() as db:
                status = self._recover(db)
            # In particular, do not ACK a receipt from the outcome of a re-read.
            return "COMMIT_UNKNOWN/" + status
    return run


class Orders:
    """Trusted lab adapters supply observations, a local source and the recovery clock.

    Each instance owns an idle connection. Every writer (including lease changes)
    takes the same account lock. No background sender or retry queue.
    """

    _locked = staticmethod(locked)
    _preflight = {"origin", "outbox", "receipt", "work", "attempt", "consumption"}

    def __init__(self, db, observe, source, clock, reconnect):
        self.db = db
        self.observe = observe
        self.source = source
        # The trusted executor binds its source before claiming a READY.
        # Once claimed, the durable attempt also pins the instance across restarts.
        self._bound_source = source
        self._instance = getattr(source, "instance_id", None)
        self.clock = clock
        self.reconnect = reconnect

    def _check_source(self, tx):
        attempt = tx.get("attempt")
        expected = attempt["instance"] if attempt is not None else self._instance
        generation = tx.get("origin")["approval"]["generation"]
        require(self.source is self._bound_source and identifier(expected) and identifier(generation)
                and self._instance == expected == self.source.instance_id
                and self.source.generation == generation,
                "SOURCE_CHANGED")

    def _lock_source(self, tx, stack):
        self._check_source(tx)
        stack.enter_context(self.source.lock)
        self._check_source(tx)

    def _terminal_empty(self, tx):
        self._check_source(tx)
        ref = tx.get("work")["ref"]
        proof = self.source.terminal(ref)
        self._check_source(tx)
        return (type(proof) is Terminal and proof.empty_for(
            self._instance, tx.get("origin")["approval"]["generation"], ref)
            and "mapping" not in tx.facts)

    def _validate_input(self, request):
        require(type(request) is Request, "INVALID_INTENT")

    def _record_origin(self, tx, original):
        tx.add("origin", original)

    @_resolve_disconnect
    def intake(self, request):
        try:
            return self._intake(request)
        except _OtherOrder:
            return "ACCOUNT_BUSY"

    def _intake(self, request):
        with self._locked(self.db, "T1") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            # The v1 writer owns this single-order account. Its work and
            # attempt have a different layout. Never interpret them as an
            # orphan or append a competing T1 to its recovery history.
            if "originals" in tx.facts and "origin" not in tx.facts:
                raise _OtherOrder
            try:
                self._validate_input(request)
                body = request.body()
                if not _paired(tx):
                    return tx.hold("ORPHAN_RECEIPT", tx.state["last_time"])
                prior = tx.get("origin")
                if prior:
                    old = prior["request"]
                    if body == old:
                        return tx.outcome("REPLAY")
                    if body["intent_id"] == old["intent_id"] or body["key"] == old["key"]:
                        return tx.outcome("INTENT_CONFLICT")
                    return tx.outcome("ACCOUNT_BUSY")
                require(not tx.state["frozen"] and tx.state["status"] == "EMPTY", "FROZEN")
                obs = self.observe("T1", None, None)
                require(obs.now == self.clock(), "CLOCK_UNTRUSTED")
                _clock(tx, obs.now)
                original = validate(request, obs)
            except _BAD as exc:
                return tx.outcome(str(exc) if type(exc) is ValueError else "INVALID_INPUT")
            self._record_origin(tx, original)
            tx.add("outbox", _binding(original))
            tx.state.update(status="PENDING", reserved=obs.approval.amount_minor)
            return tx.outcome("CREATED")

    @_resolve_disconnect
    def receive(self, ref):
        # The context manager commits both facts before the caller sees ACK.
        with self._locked(self.db, "RECEIVE") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            if not _paired(tx):
                return tx.hold("ORPHAN_RECEIPT", tx.state["last_time"])
            if not tx.get("outbox") or tx.get("outbox")["intent_id"] != ref:
                return tx.outcome("UNKNOWN_REFERENCE")
            if tx.state["status"] == "PENDING" and not tx.state["frozen"]:
                tx.add("receipt", tx.get("outbox"))
                tx.add("work", tx.get("outbox"))
                tx.state["status"] = "READY"
            return tx.outcome("ACK" if tx.get("work") else "HOLD")

    @_resolve_disconnect
    def install_lease(self, lease):
        with self._locked(self.db, "LEASE") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            now = self.clock()
            _clock(tx, now)
            check_lease(lease, now)
            previous = tx.state["lease"]
            if previous and lease.epoch <= previous["epoch"]:
                return tx.outcome("LEASE_REGRESSED")
            tx.state["lease"] = asdict(lease)
            if tx.state["status"] == "ATTEMPTED":
                tx.hold("UNKNOWN", _attempt(tx).claimed_at)
                if elapsed(tx.state["since"], now):
                    tx.state["status"] = "NEEDS_REVIEW"
                return tx.outcome(tx.state["status"])
            return tx.outcome("INSTALLED")

    def _check(self, tx, stage, presented):
        s, original, work = tx.state, tx.get("origin"), tx.get("work")
        require(_paired(tx) and work and not s["frozen"] and s["since"] is None
                and s["reserved"] == original["approval"]["amount_minor"]
                and not (set(tx.facts) - self._preflight), "UNSAFE_HISTORY")
        a = _attempt(tx)
        empty = self._terminal_empty(tx)
        require(empty, "UNPROVEN_TERMINAL")
        lease = Lease(**s["lease"])
        fence = Fence(SCOPE, original["approval"]["issuer"], work["binding_hash"],
                      (work["intent_id"], work["ref"], work["authorization_id"], work["reservation_id"]),
                      lease, True, True, empty, s["status"], a, tx.get("attempt")["hash"] if a else None,
                      tx.get("consumption")["consumed_by"] if a else None, a is None)
        obs = self.observe(stage, fence, presented)
        require(self._terminal_empty(tx), "UNPROVEN_TERMINAL")
        require(obs.now == self.clock(), "CLOCK_UNTRUSTED")
        _clock(tx, obs.now)
        check_lease(lease, obs.now)
        if stage == "T2":
            require(type(presented) is Lease and digest(asdict(presented)) == digest(asdict(lease)),
                    "LEASE_INVALID")
            # Only a proven untouched READY may close without a source barrier.
            if (type(obs) is Observation and type(obs.approval) is Approval
                    and digest(asdict(obs.approval)) == digest(original["approval"])
                    and obs.live_enabled is obs.allow_options is False and a is None
                    and s["status"] == "READY"
                    and (obs.revoked is True or obs.now >= obs.approval.expires_at)):
                _release(tx, s["reserved"], "UNATTEMPTED", 0)
                s["status"] = "CLOSED"
                return False
        recheck(stage, _request(original), obs, original, fence, presented)
        return True

    def _submit(self, ticket, guard):
        return self.source.submit(ticket, guard)

    @_resolve_disconnect
    def dispatch(self, lease):
        # Acquire the account first. Keep the source locked through DB commit,
        # including the unattempted expiry/revocation release.
        with ExitStack() as stack, self._locked(self.db, "T2") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            if tx.state["status"] != "READY":
                return tx.outcome("NOT_READY")
            try:
                self._lock_source(tx, stack)
                if not self._check(tx, "T2", lease):
                    return tx.outcome("CLOSED")
            except _BAD as exc:
                if str(exc) == "LEASE_INVALID":
                    return tx.outcome("LEASE_INVALID")
                return tx.hold("RISK_HOLD", tx.state["last_time"])
            a = Attempt(str(uuid4()), tx.get("work")["binding_hash"], lease, tx.state["last_time"])
            tx.add("consumption", dict(authorization_id=tx.get("work")["authorization_id"],
                                       consumed_by=a.attempt_id))
            tx.add("attempt", dict(value=asdict(a), hash=digest(asdict(a)),
                                   instance=self._instance))
            tx.state["status"] = "ATTEMPTED"

        # No public resume-by-attempt API. Loss of this stack frame costs liveness.
        with ExitStack() as stack, self._locked(self.db, "CALL") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            if tx.state["status"] != "ATTEMPTED":
                return tx.outcome("NOT_READY")
            try:
                self._lock_source(tx, stack)
                self._check(tx, "CALL", a)
                ticket = _ticket(tx)
                # The local source invokes the guard inside its acceptance lock.
                checked = False

                def guard():
                    nonlocal checked
                    require(not checked, "REPEATED_H3")
                    checked = self._check(tx, "H3", a)
                    return checked

                result = self._submit(deepcopy(ticket), guard)
                require(checked, "MISSING_H3")
                self._check_source(tx)
                mapped = acceptance(result, ticket)
            except _BAD:
                return tx.hold("UNKNOWN", tx.state["last_time"])
            tx.add("mapping", mapped)
            tx.state["status"] = "OPEN"
            return tx.outcome("ACCEPTED")

    @_resolve_disconnect
    def notify(self, callback):
        """Keep verified aliases and receipt-time facts. Only H7 advances fills."""
        with ExitStack() as stack, self._locked(self.db, "REPORT") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            if tx.state["status"] == "NEEDS_REVIEW":
                return tx.outcome("NEEDS_REVIEW")
            try:
                ticket = _ticket(tx)
                ref = ticket["ref"]
                self._lock_source(tx, stack)
                require(self.source.verify(ref, callback) is True, "UNVERIFIED")
                self._check_source(tx)
                require(set(callback) == {"event_id", "report_id", "fill"}
                        and digest(callback["fill"]["ticket"]) == digest(ticket), "WRONG_ORDER")
                keys = (("event", callback["event_id"], callback),
                        ("report", callback["report_id"], callback["fill"]))
                for kind, key, value in keys:
                    previous = tx.get(kind, key)
                    require(identifier(key) and (previous is None or digest(previous) == digest(value)),
                            "ALIAS_CONFLICT")
            except _BAD as exc:
                # An authenticated alias conflict cannot be erased by a clean re-query.
                if str(exc) == "ALIAS_CONFLICT":
                    tx.add("conflict", callback, str(tx.revision + 1))
                    tx.state.update(frozen=True, status="NEEDS_REVIEW")
                    return tx.outcome("QUARANTINE")
                return tx.hold("QUARANTINE", tx.state["last_time"])
            for kind, key, value in keys:
                if tx.get(kind, key) is None:
                    tx.add(kind, value, key)
            tx.state["deliveries"] += 1
            tx.add("delivery", dict(callback=callback, mapped=tx.get("mapping") is not None,
                                    revision=tx.revision + 1,
                                    watermark=tx.state["watermark"]), str(tx.state["deliveries"]))
            return tx.outcome("QUEUED")

    @_resolve_disconnect
    def recover(self):
        """Call on startup and after uncertain commits, even when pending() is empty."""
        return self._recover(self.db)

    def _recover(self, db):
        with ExitStack() as stack, self._locked(db, "RECOVER") as tx:
            if tx is None:
                return "HISTORY_DAMAGED"
            s = tx.state
            if not _paired(tx):
                return tx.hold("ORPHAN_RECEIPT", s["last_time"])
            if s["status"] == "NEEDS_REVIEW":
                return tx.outcome("NEEDS_REVIEW")
            if not tx.get("attempt"):
                return tx.outcome(s["status"])
            try:
                now = self.clock()
                _clock(tx, now)
            except _BAD:
                return tx.hold("CLOCK_UNTRUSTED", s["last_time"])
            if s["status"] == "ATTEMPTED" or not tx.get("mapping"):
                tx.hold("UNKNOWN", tx.get("attempt")["value"]["claimed_at"])
            if s["since"] is not None and elapsed(s["since"], now):
                s.update(status="NEEDS_REVIEW", frozen=True)
                return tx.outcome("NEEDS_REVIEW")
            try:
                ticket = _ticket(tx)
                ref = ticket["ref"]
                self._lock_source(tx, stack)
                accepted = acceptance(self.source.lookup(ref), ticket)
                self._check_source(tx)
                require(not tx.get("mapping") or digest(tx.get("mapping")) == digest(accepted),
                        "MAPPING_CONFLICT")
                revision = tx.revision + 1
                bounds = callback_bounds(tx.facts.get("delivery", {}), s["deliveries"],
                                         revision, s["watermark"])
                before = self.source.head(ref)
                cut = self.source.query(ref, revision)
                self._check_source(tx)
                prior = tx.get("confirmation", str(s["watermark"]))
                status, fills, remainder = verify_cut(cut, tx.get("origin"), accepted,
                                                      revision, prior, bounds)
                require(self.source.complete(ref, cut, revision) is True, "STALE_CUT")
                self._check_source(tx)
                after = self.source.head(ref)
                verify_append(before, after, ticket, cut.records)
                self._check_source(tx)
                self._verify_source(tx, accepted, cut, fills, before, after)
            except _BAD:
                return tx.hold("UNKNOWN", now)
            if not tx.get("mapping"):
                tx.add("mapping", accepted)
            for key, fill in fills.items():
                if tx.get("fill", key) is None:
                    tx.add("fill", fill, key)
            tx.add("confirmation", asdict(cut), str(cut.watermark))
            s.update(status=status, since=None, watermark=cut.watermark)
            self._settle(tx, status, remainder, cut.watermark)
            # Reconciliation alone never grants permission to unfreeze.
            return tx.outcome(status)

    def _verify_source(self, tx, accepted, cut, fills, before, after):
        """The paired coordinator additionally verifies the SIM-03 originals."""

    def _settle(self, tx, status, remainder, watermark):
        if status == "OPEN":
            tx.state["reserved"] = remainder
        else:
            _release(tx, remainder, status, watermark)
