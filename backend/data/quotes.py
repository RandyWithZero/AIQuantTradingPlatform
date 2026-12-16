"""Point-in-time reads of synthetic evidence only. No trading permissions."""

from dataclasses import astuple, dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from .outbox import require_scope, require_transaction

# Deliberately small synthetic calendars. No extrapolation to other dates.
_SESSIONS = {
    "SYNTH": ("America/New_York", {"2026-01-05", "2026-03-06", "2026-03-09"},
              ((570, 960),), "US-fixture-v1"),
    "HK_SYNTH": ("Asia/Hong_Kong", {"2026-01-05"}, ((570, 720), (780, 960)), "HK-fixture-v1"),
}


@dataclass(frozen=True)
class Quote:
    instrument_id: str
    snapshot_id: str
    as_of: datetime
    received_at: datetime
    available_at: datetime
    calendar_version: str
    adjustment_version: str
    license: str
    delayed: bool
    bid_cents: int | None
    ask_cents: int | None


def _instant(value):
    if (not isinstance(value, datetime) or value.utcoffset() != timedelta(0)
            or value.microsecond % 1000):
        raise ValueError("CLOCK_UNTRUSTED")
    return value.astimezone(UTC)


def _session(instrument, instant):
    zone, days, windows, _ = _SESSIONS[instrument]
    local = instant.astimezone(ZoneInfo(zone))
    day = local.date().isoformat()
    if day not in days:
        raise ValueError("CALENDAR_UNKNOWN")
    for start, end in windows:
        if start <= local.hour * 60 + local.minute < end:
            return day, start
    raise ValueError("SESSION_CLOSED")


def _check(quote):
    if quote.instrument_id not in _SESSIONS or not quote.snapshot_id:
        raise ValueError("REFERENCE_MISMATCH")
    if quote.license != "SYNTHETIC_ONLY":
        raise ValueError("ENTITLEMENT_MISSING")
    if quote.calendar_version != _SESSIONS[quote.instrument_id][3]:
        raise ValueError("CALENDAR_UNKNOWN")
    if quote.adjustment_version not in ("raw-v1", "split-2-for-1-v1"):
        raise ValueError("ADJUSTMENT_UNKNOWN")
    if not (_instant(quote.as_of) <= _instant(quote.received_at) <= _instant(quote.available_at)):
        raise ValueError("CLOCK_UNTRUSTED")
    if type(quote.delayed) is not bool:
        raise ValueError("SCHEMA_INVALID")


def screen(quote, at):
    """Return only usable evidence. Errors are local quarantine codes."""
    at = _instant(at)
    if quote is None:
        raise ValueError("SNAPSHOT_MISSING")
    _check(quote)
    if quote.delayed:
        raise ValueError("QUOTE_DELAYED")
    if quote.available_at > at:
        raise ValueError("QUOTE_FUTURE")
    if at - quote.as_of >= timedelta(seconds=5):
        raise ValueError("QUOTE_STALE")
    if any(type(p) is not int or p <= 0 for p in (quote.bid_cents, quote.ask_cents)):
        raise ValueError("SNAPSHOT_MISSING")
    if quote.bid_cents > quote.ask_cents:
        raise ValueError("QUOTE_CROSSED")
    if _session(quote.instrument_id, quote.as_of) != _session(quote.instrument_id, at):
        raise ValueError("SESSION_CLOSED")
    return quote


_COLUMNS = """instrument_id, snapshot_id, as_of, received_at, available_at,
              calendar_version, adjustment_version, license, delayed, bid_cents, ask_cents"""


def store(conn, scope, quote):
    require_scope(scope)
    require_transaction(conn)
    _check(quote)
    if any(p is not None and type(p) is not int for p in (quote.bid_cents, quote.ask_cents)):
        raise ValueError("SCHEMA_INVALID")
    conn.execute(f"""
        INSERT INTO data01.quote (environment, account_id, {_COLUMNS})
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    """, (*scope, *astuple(quote)))


def visible(scope, instrument, at, snapshots):
    """Same cutoff for a scoped synthetic replay and a bounded DB result."""
    require_scope(scope)
    at = _instant(at)
    candidates = [q for q in snapshots if q.instrument_id == instrument
                  and _instant(q.as_of) <= at and _instant(q.received_at) <= at
                  and _instant(q.available_at) <= at]
    if not candidates:
        raise ValueError("SNAPSHOT_MISSING")
    newest = max((q.as_of, q.available_at) for q in candidates)
    winners = [q for q in candidates if (q.as_of, q.available_at) == newest]
    if len(winners) != 1:
        raise ValueError("SNAPSHOT_AMBIGUOUS")
    return screen(winners[0], at)


def lookup(conn, scope, instrument, at):
    """Filter by knowledge time before choosing a revision. Never backfill a bad tick."""
    require_scope(scope)
    at = _instant(at)
    rows = conn.execute(f"""
        SELECT {_COLUMNS} FROM data01.quote
        WHERE environment = %s AND account_id = %s AND instrument_id = %s
          AND as_of <= %s AND received_at <= %s AND available_at <= %s
        ORDER BY as_of DESC, available_at DESC LIMIT 2
    """, (*scope, instrument, at, at, at)).fetchall()
    return visible(scope, instrument, at, (Quote(*row) for row in rows))
