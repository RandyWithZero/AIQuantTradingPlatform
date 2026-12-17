"""Single-process synthetic decisions. No executable token, queue or gateway."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from hashlib import sha256
from threading import Lock

from backend.data.outbox import SCOPE, digest
from backend.risk.model import Exposure, Mandate

from .checks import (
    Evidence, Request, access, account_stop, authorize, check_limits, identifier, instant, market, require,
)


@dataclass(frozen=True)
class Audit:
    stage: str
    route: str
    primary: str
    request_hash: str | None
    quote_hash: str | None
    original_hash: str | None
    at: str | None
    reserved_delta: int


@dataclass(frozen=True)
class _Entry:
    request: Request
    request_hash: str
    at: str
    mandate: Mandate
    hold: Exposure


def _fingerprint(req):
    if type(req) is not Request or type(req.raw) is not bytes:
        return None
    fields = (req.key, req.intent_id, req.strategy_run_id, req.strategy_version,
              req.expires_at, req.quote_hash)
    if not all(type(field) is str for field in fields):
        return None
    return digest([*fields, sha256(req.raw).hexdigest()])


class MarketGate:
    """One instance per SIMULATOR/A experiment. read(stage, route) is a trusted adapter."""

    def __init__(self, read: Callable[[str, str], Evidence]):
        self._read = read
        self._lock = Lock()
        self._by_key: dict[str, _Entry] = {}
        self._by_id: dict[str, _Entry] = {}
        self._checked: set[str] = set()
        self._min_version = 1
        self._latest_version = 1
        self._last_time: dict[str, str] = {}
        self._audit: list[Audit] = []

    @property
    def audit(self):
        with self._lock:
            return tuple(self._audit)

    @property
    def reservations(self):
        with self._lock:
            return tuple(entry.hold for entry in self._by_key.values())

    def preview(self, route: str, req: Request) -> Audit:
        return self._evaluate("PREVIEW", route, req)

    def enter(self, route: str, req: Request) -> Audit:
        return self._evaluate("ENTRY", route, req)

    def before_call(self, route: str, req: Request) -> Audit:
        return self._evaluate("CALL", route, req)

    def _evaluate(self, stage, route, req):
        with self._lock:
            fingerprint = _fingerprint(req)
            original = at = quote_hash = None
            delta = 0
            try:
                require(fingerprint and identifier(req.key) and identifier(req.intent_id),
                        "SCHEMA_INVALID")
                require(type(route) is str and route in ("US-S", "HK-S", "US-C", "US-P", "HK-C", "HK-P"),
                        "ROUTE_MISMATCH")
                try:
                    ctx = self._read(stage, route)
                except Exception as exc:
                    raise ValueError("EVIDENCE_UNAVAILABLE") from exc
                require(type(ctx) is Evidence, "EVIDENCE_UNAVAILABLE")
                access(ctx.session, stage)
                stock_denial = self._observe_account(ctx)
                at = ctx.now
                if route in ("US-S", "HK-S"):
                    original = self._by_key.get(req.key) or self._by_id.get(req.intent_id)
                    if stock_denial:
                        raise ValueError(stock_denial)
                    self._check_stock_clock(route, ctx)
                    if original:
                        require(original.request_hash == fingerprint and original.request == req,
                                "INTENT_CONFLICT")
                sample, quote = market(route, req, ctx)
                quote_hash = sha256(quote.raw).hexdigest()
                require(route in ("US-S", "HK-S"), "OPTIONS_DISABLED")
                authorize(ctx, req, sample)
                code, delta = self._stock(stage, req, fingerprint, original, ctx, sample, quote)
            except ValueError as error:
                reason = str(error)
                code = (reason if reason.isascii() and reason.isupper() and reason.isidentifier()
                        else "RISK_UNKNOWN")
            except (TypeError, AttributeError, KeyError, RecursionError, OverflowError):
                code = "RISK_UNKNOWN"
            row = Audit(stage, route if identifier(route) else "", code, fingerprint,
                        quote_hash, original.request_hash if original else None, at, delta)
            self._audit.append(row)
            return row

    def _observe_account(self, ctx: Evidence) -> str | None:
        """Latch authenticated stops under the account lock before clock or route rejection."""
        version = ctx.risk_version
        known = type(version) is int and 1 <= version < 10**20
        current = known and version >= self._min_version
        stop = account_stop(ctx)
        if current:
            self._latest_version = self._min_version = version
        # Missing version must not erase a stop against the last observed epoch.
        # A delayed, older epoch cannot invalidate a newer authorization.
        if stop and (current or not known):
            self._min_version = self._latest_version + 1
        try:
            instant(ctx.now)
        except ValueError:
            if current:
                self._min_version = version + 1
            raise
        return stop if current else "POLICY_MISMATCH"

    def _check_stock_clock(self, route, ctx):
        require(type(ctx.clock_skew_ms) is int and ctx.clock_skew_ms == 0, "CLOCK_UNTRUSTED")
        require(ctx.now >= self._last_time.get(route, ctx.now), "CLOCK_UNTRUSTED")
        self._last_time[route] = ctx.now

    def _assess(self, req, original, ctx, sample, quote, reservation_id):
        now = instant(ctx.now)
        if original:
            require(original.mandate == ctx.mandate, "POLICY_MISMATCH")
        qty, price = sample["qty"], sample["price_minor"]
        hold = Exposure(SCOPE, req.intent_id, reservation_id, ctx.mandate.instrument, quote.currency,
                        "READY", qty, price, qty * price)
        entries = [e for e in self._by_key.values() if e.hold.currency == quote.currency]
        recent = sum(e is not original and now - instant(e.at) < timedelta(minutes=1) for e in entries)
        check_limits(ctx, sample, quote, tuple(e.hold for e in entries), recent, hold,
                     recheck=original is not None)
        return hold

    def _stock(self, stage, req, fingerprint, original, ctx, sample, quote):
        if stage == "CALL":
            require(original is not None, "DECISION_MISSING")
            require(req.intent_id not in self._checked, "ALREADY_CHECKED")
        hold = self._assess(req, original, ctx, sample, quote, req.key)
        if stage == "PREVIEW":
            return "SIM_PREVIEW", 0
        if stage == "CALL":
            self._checked.add(req.intent_id)
            return "SIM_RECHECKED", 0
        if original:
            return "REPLAY", 0
        entry = _Entry(req, fingerprint, ctx.now, ctx.mandate, hold)
        self._by_key[req.key] = self._by_id[req.intent_id] = entry
        return "SIM_RESERVED", hold.reserved_cents
