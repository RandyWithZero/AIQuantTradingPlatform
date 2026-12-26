"""Exercise the DATA-02 reader through its wire format with independent expected codes."""

import json
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from backend.data import market_quotes as market

ROOT = Path(__file__).resolve().parents[2] / "contracts/market-v2"
EXAMPLES = json.loads((ROOT / "examples.json").read_bytes())
VECTORS = json.loads((ROOT / "vectors.json").read_bytes())
FIXTURE = json.loads(Path(__file__).with_name("market_quotes.json").read_bytes())
BOOKS = FIXTURE["books"]
OPTIONS = ("US-C", "US-P", "HK-C", "HK-P")


def observation(route, source=None):
    snapshot = deepcopy(EXAMPLES[route])
    if source is not None:
        snapshot["as_of"] = source
    return dict(snapshot=snapshot, snapshot_id=route + "-q1", received_at=snapshot["as_of"],
                available_at=snapshot["as_of"], license="SYNTHETIC_ONLY",
                adjustment_version="raw-v1", delayed=False, **BOOKS[route])


def encode(quote):
    return json.dumps(quote, sort_keys=True).encode()


def offset(instant, ms):
    value = datetime.fromisoformat(instant) + timedelta(milliseconds=ms)
    return value.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def check(case, quote, at):
    route = case["route"]
    raw = encode(quote)
    try:
        result = market.screen(route, at, raw)
    except ValueError as error:
        actual = str(error)
    else:
        actual = result.contract_status
        assert result.raw == raw and result.contract_id == route
        assert result.snapshot_id == quote["snapshot_id"]
        assert result.as_of == quote["snapshot"]["as_of"]
        assert result.received_at == quote["received_at"] and result.available_at == quote["available_at"]
        rule = EXAMPLES[route]["binding"]
        assert result.calendar_version == rule["calendar_version"]
        assert (result.currency, result.quote_unit) == (rule["currency"], rule["quote_unit"])
        assert (result.bid_minor, result.ask_minor) == (quote["bid_minor"], quote["ask_minor"])
        assert market.visible(route, at, [raw]) == result
    snapshot = quote["snapshot"]
    binding = EXAMPLES[route]["binding"]
    print("DATA02", case["id"], route, binding["calendar_id"], binding["calendar_version"],
          snapshot["as_of"], quote["received_at"], quote["available_at"], at, case["expect"], actual)
    assert actual == case["expect"]


@pytest.mark.parametrize("case", FIXTURE["sessions"], ids=lambda c: c["id"])
def test_session(case):
    quote = observation(case["route"], case["as_of"])
    quote["snapshot_id"] = case["id"]
    check(case, quote, case["at"])


@pytest.mark.parametrize("route", OPTIONS)
@pytest.mark.parametrize("reader", [market.screen, market.visible])
@pytest.mark.parametrize("source,decision,expected", [
    ("last-open", "last-open", "OPTIONS_DISABLED"),
    ("last-open", "cutoff", "TRADING_ENDED"),
    ("cutoff", "cutoff", "TRADING_ENDED"),
    ("pre-expiry", "pre-expiry", "TRADING_ENDED"),
    ("last-open", "expiry", "EXPIRED"),
    ("cutoff", "expiry", "EXPIRED"),
    ("pre-expiry", "expiry", "EXPIRED"),
    ("expiry", "expiry", "EXPIRED"),
    ("last-open", "post-expiry", "EXPIRED"),
    ("cutoff", "post-expiry", "EXPIRED"),
    ("pre-expiry", "post-expiry", "EXPIRED"),
    ("expiry", "post-expiry", "EXPIRED"),
])
def test_option_decision_boundary(route, reader, source, decision, expected):
    terms = EXAMPLES[route]["binding"]["terms"]
    cutoff, expiry = terms["last_trade_at"], terms["expires_at"]
    times = {
        "last-open": offset(cutoff, -1), "cutoff": cutoff,
        "pre-expiry": offset(expiry, -1), "expiry": expiry, "post-expiry": offset(expiry, 1),
    }
    raw = encode(observation(route, times[source]))
    arg = [raw] if reader is market.visible else raw
    if expected == "OPTIONS_DISABLED":
        assert reader(route, times[decision], arg).contract_status == expected
    else:
        with pytest.raises(ValueError, match=f"^{expected}$"):
            reader(route, times[decision], arg)


@pytest.mark.parametrize("route", OPTIONS)
def test_expiry_does_not_mask_invalid_latest_quote(route):
    expiry = EXAMPLES[route]["binding"]["terms"]["expires_at"]
    old = encode(observation(route, offset(expiry, -2)))
    latest = observation(route, offset(expiry, -1))
    latest.update(snapshot_id="crossed", bid_minor=3000)
    with pytest.raises(ValueError, match="^QUOTE_CROSSED$"):
        market.screen(route, expiry, encode(latest))
    with pytest.raises(ValueError, match="^QUOTE_CROSSED$"):
        market.visible(route, expiry, [old, encode(latest)])


def change(obj, path, value):
    *keys, key = path.split(".")
    for parent in keys:
        obj = obj[parent]
    assert key in obj
    if value is None:
        del obj[key]
    else:
        obj[key] = value


@pytest.mark.parametrize("case", VECTORS, ids=lambda c: c["id"])
def test_market_contract(case, tmp_path, monkeypatch):
    quote = observation(case.get("source", case["route"]))
    for path, value in case["patch"].items():
        change(quote["snapshot"], path, value)
    if "omit" in case:
        rules = json.loads((ROOT / "rules.json").read_bytes())
        change(rules, case["omit"], None)
        (tmp_path / "rules.json").write_bytes(encode(rules))
        monkeypatch.setattr(market, "_ROOT", tmp_path)
    at = quote["snapshot"]["as_of"]
    quote.update(received_at=at, available_at=at)
    check(case, quote, at)


@pytest.mark.parametrize("route", BOOKS)
@pytest.mark.parametrize("label,patch,age,expect", [
    ("future", {}, -1, "QUOTE_FUTURE"),
    ("stale", {}, 5000, "QUOTE_STALE"),
    ("delayed", {"delayed": True}, 0, "QUOTE_DELAYED"),
    ("crossed", {"bid_minor": 3000}, 0, "QUOTE_CROSSED"),
    ("one-sided", {"ask_minor": None}, 0, "SNAPSHOT_MISSING"),
    ("bool", {"bid_minor": True}, 0, "SCHEMA_INVALID"),
    ("fraction", {"ask_minor": 1000.0}, 0, "SCHEMA_INVALID"),
    ("overflow", {"ask_minor": 1000000000}, 0, "SCHEMA_INVALID"),
    ("license", {"license": ""}, 0, "ENTITLEMENT_MISSING"),
    ("adjustment", {"adjustment_version": "unknown"}, 0, "ADJUSTMENT_UNKNOWN"),
    ("extension", {"allow_options": True}, 0, "SCHEMA_INVALID"),
    ("empty-id", {"snapshot_id": ""}, 0, "SNAPSHOT_MISSING"),
])
def test_quarantine(route, label, patch, age, expect):
    quote = observation(route)
    quote.update(patch)
    check(dict(id=f"D2-{route}-{label}", route=route, expect=expect), quote,
          offset(quote["received_at"], age))


@pytest.mark.parametrize("route", BOOKS)
def test_knowledge_time(route):
    quote = observation(route)
    t = quote["received_at"]
    if route.endswith("-S"):
        quote.update(bid_minor=1000, ask_minor=1020)
    original = encode(quote)
    received, available = offset(t, 1000), offset(t, 2000)
    quote.update(snapshot_id="q2", received_at=received, available_at=available)
    if route.endswith("-S"):
        quote.update(adjustment_version="split-2-for-1-v1", bid_minor=500, ask_minor=510)
    revised = encode(quote)
    with pytest.raises(ValueError, match="QUOTE_FUTURE"):
        market.screen(route, received, revised)
    for history in ([original, revised], [revised, original, original]):
        for instant in (t, received, offset(available, -1)):
            assert market.visible(route, instant, history).raw == original
        assert market.visible(route, available, history).raw == revised
        assert market.visible(route, offset(t, 4999), history).raw == revised
        with pytest.raises(ValueError, match="QUOTE_STALE"):
            market.visible(route, offset(t, 5000), history)
    with pytest.raises(ValueError, match="SNAPSHOT_MISSING"):
        market.visible(route, received, [revised])
    with pytest.raises(ValueError, match="SNAPSHOT_AMBIGUOUS"):
        market.visible(route, available, [revised, encode(dict(quote, snapshot_id="q3"))])
    with pytest.raises(ValueError, match="SNAPSHOT_CONFLICT"):
        market.visible(route, available, [revised, encode(dict(quote, bid_minor=10))])
    with pytest.raises(ValueError, match="QUOTE_CROSSED"):
        market.visible(route, available, [original, encode(dict(quote, bid_minor=3000))])
    malformed = encode(dict(quote, ask_minor=1000.5))
    assert market.visible(route, received, [malformed, original]).raw == original
    with pytest.raises(ValueError, match="SCHEMA_INVALID"):
        market.visible(route, available, [malformed, original])


@pytest.mark.parametrize("route", BOOKS)
def test_newer_source_beats_late_revision(route):
    old = observation(route)
    t = old["received_at"]
    now = offset(t, 2000)
    old.update(available_at=now, snapshot_id="revision")
    fresh = encode(observation(route, offset(t, 1000)))
    assert market.visible(route, now, [fresh, encode(old)]).raw == fresh
    if route.endswith(("-C", "-P")):
        old.update(adjustment_version="split-2-for-1-v1")
        with pytest.raises(ValueError, match="ADJUSTMENT_UNKNOWN"):
            market.screen(route, now, encode(old))


@pytest.mark.parametrize("route", BOOKS)
def test_route_and_references(route):
    quote = observation(route)
    at = quote["received_at"]
    others = [encode(observation(other, at)) for other in BOOKS if other != route]
    with pytest.raises(ValueError, match="SNAPSHOT_MISSING"):
        market.visible(route, at, others)
    assert market.visible(route, at, others + [encode(quote)]).contract_id == route
    for raw in others:
        with pytest.raises(ValueError, match="ROUTE_MISMATCH"):
            market.screen(route, at, raw)
    snapshot = quote["snapshot"]
    for name in snapshot["stages"]:
        stages = dict(snapshot["stages"], **{name: "0" * 64})
        changed = dict(snapshot, stages=stages)
        with pytest.raises(ValueError, match="TRACE_MISMATCH"):
            market.screen(route, at, encode(dict(quote, snapshot=changed)))
    for key, value, code in (("environment", "PAPER", "SCOPE_INVALID"),
                             ("account_id", "B", "SCOPE_INVALID"),
                             ("schema_version", "1.0.0", "VERSION_INVALID"),
                             ("trace_id", EXAMPLES["HK-S" if route == "US-S" else "US-S"]["trace_id"],
                              "TRACE_MISMATCH")):
        changed = dict(snapshot, **{key: value})
        with pytest.raises(ValueError, match=code):
            market.screen(route, at, encode(dict(quote, snapshot=changed)))


@pytest.mark.parametrize("route", BOOKS)
def test_tick_size(route):
    quote = observation(route)
    for field in ("bid_minor", "ask_minor"):
        raw = encode(dict(quote, **{field: quote[field] + 1}))
        if route == "US-S":
            assert market.screen(route, quote["received_at"], raw).raw == raw
        else:
            with pytest.raises(ValueError, match="TICK_INVALID"):
                market.screen(route, quote["received_at"], raw)


def test_input_boundaries(tmp_path, monkeypatch):
    quote = observation("US-S")
    raw = encode(quote)
    at = quote["received_at"]
    for bad in (None, "2026-02-30T13:30:00.000Z", at[:-1], at[:-1] + "+00:00", at[:-1] + "1Z"):
        with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
            market.screen("US-S", bad, raw)
        with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
            market.screen("US-S", at, encode(dict(quote, available_at=bad)))
    for key in ("received_at", "available_at"):
        with pytest.raises(ValueError, match="CLOCK_UNTRUSTED"):
            market.screen("US-S", at, encode(dict(quote, **{key: offset(at, -1)})))
    with pytest.raises(ValueError, match="SNAPSHOT_MISSING"):
        market.screen("US-S", at, None)
    with pytest.raises(ValueError, match="ROUTE_MISMATCH"):
        market.screen("SYNTH", at, raw)
    for bad in (b"{}", b"{", b'{"snapshot": null,' + raw[1:],
                raw.replace(b'"qty": 10', b'"qty": 10, "qty": 10')):
        with pytest.raises(ValueError, match="SCHEMA_INVALID|SNAPSHOT_MISSING"):
            market.screen("US-S", at, bad)
    monkeypatch.setattr(market, "_ROOT", tmp_path)
    with pytest.raises(ValueError, match="RULE_MISSING"):
        market.screen("US-S", at, raw)
    rules = json.loads((ROOT / "rules.json").read_bytes())
    rules["calendars"]["HK-OPT"]["sessions"]["FULL"][0][0] = "09:30"
    (tmp_path / "rules.json").write_bytes(encode(rules))
    with pytest.raises(ValueError, match="RULE_MISSING"):
        market.screen("US-S", at, raw)


def with_trailing_space(raw):
    padded = raw + b" "
    assert len(padded) == len(raw) + 1
    assert padded[:-1] == raw and padded[-1] == 0x20
    assert json.loads(padded) == json.loads(raw)
    return padded


def stock_history(route, source):
    base = observation(route)
    snapshot = base["snapshot"]
    assert snapshot["contract_id"] == route
    assert snapshot["binding"]["market"] == route[:2]
    assert snapshot["as_of"] == base["received_at"] == base["available_at"] == source
    assert base["snapshot_id"] == f"{route}-q1"

    # Q uses the local encoder. O and R follow the split in test_knowledge_time.
    quote = encode(dict(base, snapshot_id=f"Q-{route}"))
    original = encode(dict(base, bid_minor=1000, ask_minor=1020))
    revised = encode(dict(base, snapshot_id="q2", received_at=offset(source, 1000),
                          available_at=offset(source, 2000), adjustment_version="split-2-for-1-v1",
                          bid_minor=500, ask_minor=510))
    return {"Q": quote, "Q+": with_trailing_space(quote),
            "O": original, "O+": with_trailing_space(original), "R": revised}


@pytest.mark.parametrize("route,source", [
    pytest.param("US-S", "2026-03-09T13:30:00.000Z", id="US-S"),
    pytest.param("HK-S", "2026-03-09T05:00:00.000Z", id="HK-S"),
])
@pytest.mark.parametrize("delay,order,expected", [
    pytest.param(0, ("Q", "Q"), "Q", id="replay"),
    pytest.param(0, ("Q+", "Q+"), "Q+", id="replay-padded"),
    pytest.param(0, ("Q", "Q+"), "SNAPSHOT_CONFLICT", id="A3"),
    pytest.param(0, ("Q+", "Q"), "SNAPSHOT_CONFLICT", id="A3-reverse"),
    pytest.param(2000, ("O", "O"), "O", id="old-replay"),
    pytest.param(2000, ("O+", "O+"), "O+", id="old-replay-padded"),
    pytest.param(2000, ("O", "R"), "R", id="revision"),
    pytest.param(2000, ("O+", "R"), "R", id="revision-padded"),
    pytest.param(2000, ("O", "O+", "R"), "SNAPSHOT_CONFLICT", id="B4"),
    pytest.param(2000, ("R", "O+", "O"), "SNAPSHOT_CONFLICT", id="B4-reverse"),
])
def test_visible_trailing_space(route, source, delay, order, expected):
    records = stock_history(route, source)
    at = offset(source, delay)
    # Equal deliveries must compare by bytes even when received in separate buffers.
    history = [memoryview(records[key]).tobytes() for key in order]
    if expected == "SNAPSHOT_CONFLICT":
        with pytest.raises(ValueError) as error:
            market.visible(route, at, history)
        assert str(error.value) == expected
    else:
        assert market.visible(route, at, history).raw == records[expected]
