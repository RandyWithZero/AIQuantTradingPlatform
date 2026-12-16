from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from backend.data.outbox import SCOPE
from backend.data.quotes import screen, visible


@pytest.mark.parametrize("age", [-1, 0, 4999, 5000, 5001])
def test_age(tick, age):
    at = tick.as_of + timedelta(milliseconds=age)
    if 0 <= age < 5000:
        assert screen(tick, at) == tick
    else:
        with pytest.raises(ValueError, match="QUOTE_FUTURE" if age < 0 else "QUOTE_STALE"):
            screen(tick, at)


@pytest.mark.parametrize("changes,code", [
    ({"bid_cents": 1002}, "QUOTE_CROSSED"), ({"ask_cents": None}, "SNAPSHOT_MISSING"),
    ({"delayed": True}, "QUOTE_DELAYED"), ({"calendar_version": "unknown"}, "CALENDAR_UNKNOWN"),
    ({"license": "unknown"}, "ENTITLEMENT_MISSING"), ({"adjustment_version": ""}, "ADJUSTMENT_UNKNOWN"),
])
def test_quarantine(tick, changes, code):
    with pytest.raises(ValueError, match=code):
        screen(replace(tick, **changes), tick.as_of)


def test_missing_snapshot(tick):
    with pytest.raises(ValueError, match="SNAPSHOT_MISSING"):
        screen(None, tick.as_of)


def test_split_revision(tick):
    received = tick.as_of + timedelta(seconds=1)
    available = received + timedelta(seconds=1)
    revised = replace(tick, snapshot_id="q2", bid_cents=500, ask_cents=501, received_at=received,
                      available_at=available, adjustment_version="split-2-for-1-v1")
    with pytest.raises(ValueError, match="QUOTE_FUTURE"):
        screen(revised, received)
    assert screen(revised, available) == revised
    assert screen(tick, received).bid_cents == 999
    for history in ([tick, revised], [revised, tick]):
        assert visible(SCOPE, "SYNTH", received, history) == tick
        assert visible(SCOPE, "SYNTH", available, history) == revised
    with pytest.raises(ValueError, match="SNAPSHOT_MISSING"):
        visible(SCOPE, "SYNTH", received, [revised])


def test_no_fallback_or_arbitrary_tie_break(tick):
    later = tick.as_of + timedelta(seconds=1)
    bad = replace(tick, snapshot_id="q2", available_at=later, bid_cents=1002)
    with pytest.raises(ValueError, match="QUOTE_CROSSED"):
        visible(SCOPE, "SYNTH", later, [bad, tick])
    with pytest.raises(ValueError, match="SNAPSHOT_AMBIGUOUS"):
        visible(SCOPE, "SYNTH", later, [bad, replace(bad, snapshot_id="q3")])


@pytest.mark.parametrize("instrument,iso,open_now", [
    ("HK_SYNTH", "2026-01-05T03:59:59Z", True),
    ("HK_SYNTH", "2026-01-05T04:00:00Z", False),
    ("HK_SYNTH", "2026-01-05T04:59:59Z", False),
    ("HK_SYNTH", "2026-01-05T05:00:00Z", True),
    ("SYNTH", "2026-03-06T13:30:00Z", False),
    ("SYNTH", "2026-03-06T14:30:00Z", True),
    ("SYNTH", "2026-03-09T13:29:59Z", False),
    ("SYNTH", "2026-03-09T13:30:00Z", True),
])
def test_calendar(tick, instrument, iso, open_now):
    at = datetime.fromisoformat(iso)
    quote = replace(tick, instrument_id=instrument, as_of=at, received_at=at, available_at=at,
                    calendar_version="HK-fixture-v1" if instrument == "HK_SYNTH" else "US-fixture-v1")
    if open_now:
        assert screen(quote, at) == quote
    else:
        with pytest.raises(ValueError, match="SESSION_CLOSED"):
            screen(quote, at)


def test_no_clock_guess(tick):
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        screen(tick, tick.as_of.replace(tzinfo=None))
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        screen(replace(tick, received_at=tick.as_of - timedelta(seconds=1)), tick.as_of)
