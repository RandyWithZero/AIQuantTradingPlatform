"""Four independent synthetic buyer trials. No server or execution path."""
import json
import sqlite3
import sys
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backend.options.chain import Context
from backend.options.long_only import _rising, long_only_trial

ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "fixtures/synthetic/options"
CASES = json.loads((SAMPLES / "long-only.json").read_bytes())
CONTEXT = Context(**json.loads((SAMPLES / "market.json").read_bytes())["context"])
EXAMPLES = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())
ROUTES = ("US-C", "US-P", "HK-C", "HK-P")


@pytest.fixture(autouse=True)
def guard(monkeypatch):
    calls = []

    def trace(frame, event, arg):
        name = frame.f_globals.get("__name__", "")
        if event == "call" and name.startswith(("backend.oms", "backend.personal", "backend.core",
                                               "backend.simulator", "backend.risk")):
            calls.append((name, frame.f_code.co_name))

    def no_db(*args, **kwargs):
        pytest.fail("unexpected SQLite connection")

    monkeypatch.setattr(sqlite3, "connect", no_db)
    previous = sys.getprofile()
    sys.setprofile(trace)
    try:
        yield
    finally:
        sys.setprofile(previous)
    assert calls == []


def tick(route, i, *, start=None, book=None, **changes):
    case = CASES[route]
    base = start or case["start"]
    t = datetime.fromisoformat(base) + timedelta(seconds=i)
    at = t.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    bid, ask = book or case["books"][i]
    doc = dict(snapshot=dict(EXAMPLES[route], as_of=at), snapshot_id=route + "/" + at,
               received_at=at, available_at=at, license="SYNTHETIC_ONLY", delayed=False,
               bid_minor=bid, ask_minor=ask, adjustment_version="raw-v1")
    doc.update(changes)
    return at, json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def trial(route, ticks):
    return long_only_trial(route, ticks, context=CONTEXT)


@pytest.mark.parametrize("route", ROUTES)
def test_trial(route):
    case = CASES[route]
    stream = [tick(route, i) for i in range(4)]
    result = trial(route, stream)
    assert result == trial(route, stream)
    assert (result.route, result.status, result.currency) == (route, "OPTIONS_DISABLED", case["currency"])
    assert (result.multiplier, result.shares_per_contract) == (case["multiplier"], case["shares"])
    segment, = result.segments
    assert segment.outcome == "CLOSED"
    assert (segment.entry_minor, segment.exit_minor) == (case["books"][2][1], case["books"][3][0])
    assert segment.quote_ids == tuple(json.loads(raw)["snapshot_id"] for _, raw in stream)
    assert (result.cash_minor, result.fees_minor, result.net_minor, result.open_contracts) == (
        case["final_balance"], 200, case["net"], 0)
    assert segment.cash_minor == result.cash_minor and segment.net_minor == result.net_minor
    assert result.net_minor == (segment.exit_minor - segment.entry_minor) * result.multiplier - 200
    opened = trial(route, stream[:3])
    assert opened.cash_minor == case["entry_balance"]
    print("CLOSED", "entry_balance", opened.cash_minor, json.dumps(asdict(result), sort_keys=True))

    # Only the second quote decides, even when a later price clears the threshold.
    stream[1] = tick(route, 1, book=case["hold"])
    stream.append(tick(route, 4, book=(500, 510)))
    flat = trial(route, stream)
    assert flat.segments[0].outcome == "NOT_TRIGGERED"
    assert (flat.cash_minor, flat.fees_minor, flat.net_minor, flat.open_contracts) == (1000000, 0, 0, 0)
    print("HOLD", route, flat.cash_minor, flat.fees_minor, flat.net_minor)


@pytest.mark.parametrize("route", ROUTES)
def test_exact_100_bps(route):
    # Independent legal sums: US 500 -> 505, HK 200 -> 202.
    books = [(245, 255), (250, 255)] if route.startswith("US") else [(98, 102), (100, 102)]
    assert sum(books[1]) * 100 == sum(books[0]) * 101
    result = trial(route, [tick(route, i, book=b) for i, b in enumerate(books)])
    assert result.segments[0].outcome == "NOT_TRIGGERED"
    assert result.fees_minor == result.net_minor == 0
    print("EQUALITY", route, books, result.segments[0].outcome)


@pytest.mark.parametrize("route", ROUTES)
def test_incomplete(route):
    ticks = [tick(route, i) for i in range(4)]
    assert trial(route, []).segments[0].outcome == "INSUFFICIENT_DATA"
    assert trial(route, ticks[:1]).segments[0].outcome == "INSUFFICIENT_DATA"
    empty = trial(route, ticks[:2] + [tick(route, 2, ask_minor=None)])
    assert empty.segments[0].outcome == "NO_ENTRY"
    assert (empty.cash_minor, empty.net_minor, empty.fees_minor) == (1000000, 0, 0)
    missing = trial(route, ticks[:3] + [tick(route, 3, bid_minor=None)])
    assert missing.segments[0].outcome == "OPEN"
    assert missing.net_minor is missing.segments[0].net_minor is None
    assert (missing.open_contracts, missing.cash_minor, missing.fees_minor) == (
        1, CASES[route]["entry_balance"], 100)
    print("OPEN", route, missing.cash_minor, missing.fees_minor, missing.net_minor)


@pytest.mark.parametrize("route", ROUTES)
def test_distinct_visible_quotes(route):
    a, b, c, d = [tick(route, i) for i in range(4)]
    assert trial(route, [a, a, b, (c[0], a[1]), c, c, d]) == trial(route, [a, b, c, d])
    with pytest.raises(ValueError, match="SNAPSHOT_CONFLICT"):
        trial(route, [a, (a[0], a[1] + b" ")])
    with pytest.raises(ValueError, match="QUOTE_FUTURE"):
        trial(route, [a, tick(route, 1, available_at=c[0])])
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        trial(route, [a, c, b])
    with pytest.raises(ValueError, match="QUOTE_SEQUENCE_INVALID"):
        trial(route, [a, b, tick(route, 1, snapshot_id="other")])
    with pytest.raises(ValueError, match="QUOTE_SEQUENCE_INVALID"):
        trial(route, [a, (c[0], b[1]), (d[0], c[1])])
    later = tick(route, 4, book=CASES[route]["books"][3])
    result = trial(route, [a, b, tick(route, 2, delayed=True), d, later])
    assert result.segments[0].entry_minor == CASES[route]["books"][3][1]


@pytest.mark.parametrize("route", ["HK-C", "HK-P"])
def test_hk_break(route):
    morning = [tick(route, i, start="2026-03-09T01:35:00.000Z") for i in range(3)]
    lunch = tick(route, 0, start="2026-03-09T04:30:00.000Z")
    pm = [tick(route, i) for i in range(4)]
    reset = trial(route, morning[:2] + [lunch] + pm)
    assert [s.outcome for s in reset.segments] == ["NO_ENTRY", "CLOSED"]
    assert reset.cash_minor == CASES[route]["final_balance"]
    assert trial(route, morning + pm).net_minor is None
    assert trial(route, morning + pm).segments == trial(route, morning).segments
    both = trial(route, morning + [tick(route, 3, start="2026-03-09T01:35:00.000Z")] + pm)
    assert both.net_minor == 2 * CASES[route]["net"]
    assert both.fees_minor == 400 and both.cash_minor == 1000000 + both.net_minor


def test_stale_and_missing_updates_do_not_advance_the_signal():
    route = "US-C"
    a = tick(route, 0)
    stale = tick(route, 5, book=(95, 100))[0], a[1]
    missing = tick(route, 6, book=(95, 100), ask_minor=None)
    valid = tick(route, 7, book=(95, 100))
    result = trial(route, [stale, missing, valid])
    assert result.segments[0].quote_ids == (json.loads(valid[1])["snapshot_id"],)
    assert result.segments[0].outcome == "INSUFFICIENT_DATA"
    with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
        trial(route, [tick(route, 1, received_at=a[0])])


@pytest.mark.parametrize("route", ROUTES)
def test_cutoff(route):
    hour = "19:44" if route.startswith("US") else "07:29"
    start = "2026-03-20T" + hour + ":57.000Z"
    ticks = [tick(route, i, start=start) for i in range(4)]
    expired = tick(route, 0, start=EXAMPLES[route]["binding"]["terms"]["expires_at"])
    assert trial(route, ticks + [expired]).segments[0].outcome == "OPEN"


def test_cash_includes_fees():
    # Legal HK-C ask of 20000 consumes the entire opening cash before the fee.
    first = [tick("HK-C", i) for i in range(2)]
    reject = trial("HK-C", first + [tick("HK-C", 2, book=(19998, 20000))])
    assert reject.segments[0].outcome == "INSUFFICIENT_CASH"
    assert (reject.cash_minor, reject.open_contracts, reject.fees_minor) == (1000000, 0, 0)
    exact = trial("HK-C", first + [tick("HK-C", 2, book=(19996, 19998))])
    assert (exact.cash_minor, exact.open_contracts, exact.fees_minor, exact.net_minor) == (0, 1, 100, None)


def test_approved_arithmetic_and_off_tick_rejection():
    # The decision card's examples are arithmetic only. Never relax market-v2.
    assert _rising(195, 197) and not _rising(195, 196)
    assert _rising(242, 245) and not _rising(242, 244)
    assert (106 - 102) * 100 - 200 == 200
    assert (127 - 125) * 40 - 200 == -120
    for route, book in [("US-C", (100, 102)), ("HK-P", (122, 125))]:
        with pytest.raises(ValueError, match="TICK_INVALID"):
            trial(route, [tick(route, 0, book=book)])


def test_disabled_and_bound():
    for flag in ("live_enabled", "allow_options"):
        with pytest.raises(ValueError, match="CONFIG_UNSAFE"):
            long_only_trial("US-C", [], context=replace(CONTEXT, **{flag: True}))
    for stock in ("US-S", "HK-S"):
        with pytest.raises(ValueError, match="ROUTE_MISMATCH"):
            trial(stock, [])
    with pytest.raises(ValueError, match="ROUTE_MISMATCH"):
        trial("US-C", [tick("HK-C", 0)])
    for field, reason in (("multiplier", "OPTION_MULTIPLIER_INVALID"),
                          ("deliverable", "OPTION_DELIVERABLE_INVALID")):
        at, raw = tick("US-P", 0)
        packet = json.loads(raw)
        del packet["snapshot"]["binding"]["terms"][field]
        with pytest.raises(ValueError, match=reason):
            trial("US-P", [(at, json.dumps(packet).encode())])
