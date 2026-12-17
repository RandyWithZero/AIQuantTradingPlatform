"""One synthetic account. The caller owns the outer account/source transaction."""

from dataclasses import dataclass
from uuid import uuid4

from backend.data.outbox import SCOPE
from backend.risk.dispatch import Lease

from .checks import Evidence, access, authorize, identifier, market, require
from .gate import Audit, MarketGate, _Entry, _fingerprint
from .issuance import (
    Clearance, Issuance, Locked, Source, Submission, _dispatch_check, _sign, _SupersededLease, bind,
)


@dataclass(frozen=True)
class Result:
    audit: Audit
    issued: Issuance | None = None
    clearance: Clearance | None = None


@dataclass(frozen=True)
class Counts:
    authorizations: int
    reservations: int
    calls: int
    guards: int


class StockIssuer(MarketGate):
    """Use check for every handoff. No DB write, release, retry or gateway submission."""

    def __init__(self, read, read_locked):
        super().__init__(read)
        self._read_locked = read_locked
        self._issued: dict[str, Issuance] = {}
        self._claims: dict[str, tuple[Lease, str]] = {}
        self._calls: dict[str, str] = {}
        self._guards: set[str] = set()
        self._blocked: set[str] = set()
        self._uncertain = False

    @property
    def counts(self):
        with self._lock:
            return Counts(len(self._issued), len(self._by_key), len(self._calls), len(self._guards))

    @property
    def issuances(self):
        with self._lock:
            return tuple(self._issued.values())

    def _stock(self, stage, req, fingerprint, original, ctx, sample, quote):
        require(stage == "PREVIEW", "ISSUER_REQUIRED")
        self._assess(req, original, ctx, sample, quote,
                     original.hold.reservation_id if original else req.key)
        return "SIM_PREVIEW", 0

    def _observe_account(self, ctx):
        version = ctx.risk_version
        known = type(version) is int and 1 <= version < 10**20
        try:
            denial = super()._observe_account(ctx)
        except ValueError:
            if not known:
                self._min_version = self._latest_version + 1
            raise
        if type(ctx.clock_skew_ms) is not int or ctx.clock_skew_ms != 0:
            if not known or version == self._latest_version:
                self._min_version = self._latest_version + 1
            return "CLOCK_UNTRUSTED"
        return denial

    def _check_stock_clock(self, route, ctx):
        if ctx.now < self._last_time.get(route, ctx.now):
            self._min_version = self._latest_version + 1
            raise ValueError("CLOCK_UNTRUSTED")
        super()._check_stock_clock(route, ctx)

    def _ledger(self, stage, route, req, ctx, issued):
        require(not self._uncertain, "COMMIT_UNKNOWN")
        # A failed read or an unmatched proposal freezes this entire experiment.
        self._uncertain = True
        try:
            view = self._read_locked(stage, route, req.key, req.intent_id)
        except Exception as exc:
            raise ValueError("EVIDENCE_UNAVAILABLE") from exc
        require(type(view) is Locked and view.scope == SCOPE
                and view.locked is view.history_verified is True, "UNSAFE_HISTORY")
        expected = (issued.digest(),) if issued else ()
        book = tuple(sorted((i.digest(), i.hold.reserved_cents) for i in self._issued.values()))
        require(view.by_key == view.by_id == expected and type(view.reservations) is tuple
                and all(type(row) is tuple and len(row) == 2 and type(row[0]) is str
                        and type(row[1]) is int for row in view.reservations)
                and tuple(sorted(view.reservations)) == book, "COMMIT_UNKNOWN")
        require(view.now == ctx.now, "CLOCK_UNTRUSTED")
        source = view.source
        require(type(source) is Source and source.name == "LOCAL_SIM"
                and identifier(source.instance) and identifier(source.generation)
                and (not issued or source == issued.source), "SOURCE_CHANGED")
        self._uncertain = False
        return view

    def check(self, stage, route, submission: Submission, presented=None) -> Result:
        with self._lock:
            req = submission.risk if type(submission) is Submission else None
            fingerprint = _fingerprint(req)
            at = quote_hash = original = issued = clearance = None
            delta = 0
            try:
                require(type(stage) is str and stage in ("T1", "T2", "CALL", "H3"), "FORBIDDEN")
                require(type(route) is str and route in ("US-S", "HK-S", "US-C", "US-P", "HK-C", "HK-P"),
                        "ROUTE_MISMATCH")
                try:
                    ctx = self._read(stage, route)
                except Exception as exc:
                    raise ValueError("EVIDENCE_UNAVAILABLE") from exc
                require(type(ctx) is Evidence, "EVIDENCE_UNAVAILABLE")
                access(ctx.session, stage)
                denial = self._observe_account(ctx)
                at = ctx.now
                require(fingerprint and identifier(req.key) and identifier(req.intent_id),
                        "SCHEMA_INVALID")
                if route in ("US-S", "HK-S"):
                    original = self._by_key.get(req.key) or self._by_id.get(req.intent_id)
                    require(not denial, denial)
                    self._check_stock_clock(route, ctx)
                    require(not original or original.request == req, "INTENT_CONFLICT")
                sample, quote = market(route, req, ctx)
                quote_hash = req.quote_hash
                require(route in ("US-S", "HK-S"), "OPTIONS_DISABLED")
                require((req.strategy_run_id, req.strategy_version) == ("run", "v2"),
                        "AUTH_SCOPE_MISMATCH")
                authorize(ctx, req, sample)
                hashes = bind(route, submission, sample)
                prior = self._issued.get(req.intent_id)
                view = self._ledger(stage, route, req, ctx, prior)
                require(prior or stage == "T1", "DECISION_MISSING")
                hold = self._assess(req, original, ctx, sample, quote,
                                    prior.hold.reservation_id if prior else str(uuid4()))
                if prior:
                    require(hashes == (prior.approval.intent_hash, prior.order_hash)
                            and hold == prior.hold and fingerprint == prior.request_hash,
                            "BINDING_CHANGED")
                if stage != "T1":
                    clearance = self._dispatch(stage, ctx, submission, prior, view, presented)
                    issued, code = prior, "SIM_RECHECKED"
                elif prior:
                    issued, code = prior, "REPLAY"
                else:
                    require(presented is view.fence is view.ticket_hash is view.grant is None,
                            "UNEXPECTED_ATTEMPT")
                    issued, clearance = _sign(ctx, submission, sample, quote, fingerprint,
                                              hashes, view.source, hold)
                    entry = _Entry(req, fingerprint, ctx.now, ctx.mandate, hold)
                    self._by_key[req.key] = self._by_id[req.intent_id] = entry
                    self._issued[req.intent_id] = issued
                    code, delta = "SIM_ISSUED", hold.reserved_cents
            except _SupersededLease:
                code = "LEASE_INVALID"
            except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError) as exc:
                reason = str(exc)
                code = (reason if type(exc) is ValueError and reason.isascii()
                        and reason.isupper() and reason.isidentifier() else "RISK_UNKNOWN")
                if original and original.request == req:
                    # A duplicate of an already passed stage cannot fence its winner.
                    completed = {"T2": self._claims, "CALL": self._calls, "H3": self._guards}
                    if stage in completed and req.intent_id not in completed[stage]:
                        self._blocked.add(req.intent_id)
            row = Audit(stage if identifier(stage) else "", route if identifier(route) else "",
                        code, fingerprint, quote_hash, original.request_hash if original else None,
                        at, delta)
            self._audit.append(row)
            return Result(row, issued, clearance)

    def _dispatch(self, stage, ctx, submission, issued, view, presented):
        ref = issued.hold.intent_id
        require(ref not in self._blocked, "FENCED")
        if stage == "T2":
            require(ref not in self._claims, "ALREADY_CLAIMED")
        clearance = _dispatch_check(stage, ctx, submission, issued, view, presented)
        if stage == "T2":
            self._claims[ref] = (view.fence.lease, ctx.now)
        else:
            require(self._claims.get(ref) == (view.fence.lease, presented.claimed_at),
                    "ATTEMPT_MISMATCH")
            if stage == "CALL":
                require(ref not in self._calls, "ALREADY_CHECKED")
                self._calls[ref] = view.ticket_hash
            else:
                require(self._calls.get(ref) == view.ticket_hash, "CALL_MISMATCH")
                require(ref not in self._guards, "REPEATED_H3")
                self._guards.add(ref)
        return clearance
