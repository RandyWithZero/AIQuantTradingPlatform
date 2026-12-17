"""Check each source location independently of the projected balances."""

import json
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path

import pytest

from backend.options.chain import Context, Rejected
from backend.options.lifecycle import index


ROOT = Path(__file__).resolve().parents[2]
SAMPLES = ROOT / "fixtures/synthetic"
HISTORIES = SAMPLES / "option-lifecycle"
CONTEXT = Context(**json.loads((SAMPLES / "options/market.json").read_bytes())["context"])
EXPECTED = json.loads((HISTORIES / "expected.json").read_bytes())
COUNTS = {"US-C": 4, "US-P": 9, "HK-C": 4, "HK-P": 9}
STEPS = [(route, i) for route, count in COUNTS.items() for i in range(count)]


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode("ascii")


def digest(data):
    return sha256(data).hexdigest()


def load(route):
    return index.read_index(route=route, context=CONTEXT)


def verify(route, pages):
    return index.verify_pages(pages, route=route, context=CONTEXT)


def reject(route, pages, reason, prefix, expected, incoming):
    with pytest.raises(index.PageRejected) as caught:
        verify(route, pages)
    error = caught.value
    assert error.reasons == (reason,)
    assert error.prefix == prefix
    assert (error.expected, error.incoming) == (expected, incoming)


@pytest.mark.parametrize("route", COUNTS)
def test_originals_and_all_locations(route):
    result = load(route)
    raw = (HISTORIES / f"{route}.json").read_bytes()
    positions = (ROOT / "contracts/market-v2/examples.json").read_bytes()
    assert (result.history_raw, result.positions_raw) == (raw, positions)
    history = json.loads(raw)
    position = json.loads(positions)[route]
    binding = position["binding"]
    record = json.loads(result.index_raw)
    assert result.index_raw == encode(record)
    assert set(record) == {"path", "file_sha256", "plan_sha256", "header", "events"}
    assert record["header"] == {k: v for k, v in history.items() if k != "events"}
    assert len(record["events"]) == COUNTS[route]
    print("INDEX", route, result.index_raw.decode())
    assert len(result.pages) == COUNTS[route]
    assert result.projection.status == "OPTIONS_DISABLED"
    assert not result.projection.duplicates
    assert verify(route, result.pages * 3) == result
    for i, (page, event, row, expected) in enumerate(zip(
        result.pages, history["events"], result.projection.rows, EXPECTED[route], strict=True
    )):
        data = json.loads(page)
        assert encode(data) == page
        assert data["evidence_version"] == "1.0.0"
        assert data["format"] == "option-history-1" and data["schema_version"] == "2.0.0"
        assert data["source"] == "STATIC_SYNTHETIC"
        assert data["route"] == data["contract_id"] == route
        assert data["environment"] == "SIMULATOR" and data["account_id"] == "A"
        assert data["trace_id"] == position["trace_id"]
        for key in ("market", "security_type", "instrument_id", "venue", "currency",
                    "calendar_id", "calendar_version"):
            assert data[key] == binding[key]
        assert data["path"] == f"fixtures/synthetic/option-lifecycle/{route}.json"
        assert data["file_sha256"] == digest(raw)
        assert data["plan_sha256"] == digest(encode(history))
        assert data["position_file"] == "contracts/market-v2/examples.json"
        assert data["position_file_sha256"] == digest(positions)
        assert data["position_pointer"] == f"/{route}"
        assert data["position_sha256"] == history["position_sha256"] == digest(encode(position))
        assert data["ordinal"] == i + 1 and data["count"] == COUNTS[route]
        assert data["pointer"] == f"/events/{i}"
        assert data["event"] == event
        for key in ("path", "file_sha256", "plan_sha256"):
            assert record[key] == data[key]
        assert record["events"][i] == {"ordinal": i + 1, "pointer": f"/events/{i}", "event": event}
        assert row.event_id == event["id"] == f"{route}/{i + 1}"
        assert (row.at, row.qty, row.target) == (event["at"], event["qty"], event.get("target"))
        actual = [asdict(row)[key] for key in EXPECTED["columns"]]
        assert actual == expected
        print("STEP", page.decode(), expected, actual)


@pytest.mark.parametrize("route,i", STEPS)
def test_repeat_late_and_conflicting_copy(route, i):
    result = load(route)
    pages = result.pages
    original = pages[i]
    assert verify(route, pages[:i] + (original,) + pages[i:] + (original,)) == result
    data = json.loads(original)
    data["event"]["qty"] += 1
    changed = encode(data)
    reject(route, pages[:i] + (changed,), "EVENT_CONFLICT", pages[:i], original, changed)
    reject(route, pages + (changed,), "EVENT_CONFLICT", pages, original, changed)


@pytest.mark.parametrize("route,i", STEPS)
def test_missing_or_displaced_page_stops_before_gap(route, i):
    pages = load(route).pages
    reject(route, pages[:i], "PAGE_MISSING", pages[:i], pages[i], None)
    first = min(i, len(pages) - 2)
    shuffled = list(pages)
    shuffled[first], shuffled[first + 1] = shuffled[first + 1], shuffled[first]
    reject(route, shuffled, "SEQUENCE_INVALID", pages[:first], pages[first], pages[first + 1])
    assert verify(route, iter(pages[:i] + pages)).pages == pages


@pytest.mark.parametrize("route,i", STEPS)
@pytest.mark.parametrize("old_format", ["offline-history-1", "OFFLINE_SAMPLE"])
def test_same_position_cannot_bridge_other_histories(route, i, old_format):
    pages = load(route).pages
    wrong = encode({**json.loads(pages[i]), "format": old_format})
    reject(route, pages[:i] + (wrong,) + pages[i:], "VERSION_INVALID", pages[:i], pages[i], wrong)


@pytest.mark.parametrize("field,value", [
    ("position_sha256", "0" * 64), ("plan_sha256", "0" * 64), ("file_sha256", "0" * 64),
    ("position_file_sha256", "0" * 64), ("position_pointer", "/HK-P"),
    ("path", "another.json"), ("pointer", "/events/3"), ("ordinal", 5.0),
    ("count", 5), ("calendar_version", "hk-opt-2"), ("trace_id", "other"),
    ("account_id", "B"), ("environment", "OTHER"), ("contract_id", "HK-P"),
])
def test_relabelled_reversal(field, value):
    pages = load("US-P").pages
    wrong = encode({**json.loads(pages[4]), field: value})
    reject("US-P", pages[:4] + (wrong,), "EVENT_CONFLICT", pages[:4], pages[4], wrong)


@pytest.mark.parametrize("route", ["US-P", "HK-P"])
def test_assignment_reversal_and_reassignment_are_distinct(route):
    result = load(route)
    pages = result.pages
    first, undo, second = result.projection.rows[3:6]
    assert undo.target == first.event_id != second.event_id
    assert first.qty == undo.qty == 2 and second.qty == 1
    assert first.shares_delta == -undo.shares_delta == 2 * second.shares_delta
    assert first.cash_delta_minor == -undo.cash_delta_minor == 2 * second.cash_delta_minor
    for i, key, replacement in [(2, "target", first.event_id), (4, "target", second.event_id),
                                (5, "at", first.at), (5, "qty", True)]:
        data = json.loads(pages[i])
        data["event"][key] = replacement
        wrong = encode(data)
        reject(route, pages[:i] + (wrong,), "EVENT_CONFLICT", pages[:i], pages[i], wrong)
    reject(route, pages[:3] + pages[5:], "SEQUENCE_INVALID", pages[:3], pages[3], pages[5])


def test_legacy_sources_stay_separate():
    oms = json.loads((SAMPLES / "oms/history.json").read_bytes())
    trials = json.loads((ROOT / "tests/core_markets/trials.json").read_bytes())
    assert set(oms) == {"US-P", "HK-P"}
    for route in COUNTS:
        pages = load(route).pages
        for event in trials[route]["history"] + oms.get(route, []):
            legacy = encode(event)
            reject(route, (legacy,), "PAGE_INVALID", (), pages[0], legacy)
    hk = load("HK-C").projection.rows[-1]
    assert (hk.kind, hk.qty, hk.shares_delta) == ("EXERCISE", 2, 100)
    assert trials["HK-C"]["expected"][1][-1] == 50
    assert trials["HK-C"]["history"][2][1] == "VOID"


@pytest.mark.parametrize("route", COUNTS)
def test_wrong_route_and_corrupt_page(route):
    pages = load(route).pages
    other = load(("HK" if route.startswith("US") else "US") + route[2:]).pages
    reject(route, pages[:1] + other[1:], "ROUTE_MISMATCH", pages[:1], pages[1], other[1])
    for bad in (None, b"\xff", b"{", b'{"id":1,"id":1}', bytearray(pages[0])):
        reject(route, (bad,), "PAGE_INVALID", (), pages[0], bad)
    for key in ("schema_version", "evidence_version"):
        bad = encode({**json.loads(pages[0]), key: "unknown"})
        reject(route, (bad,), "VERSION_INVALID", (), pages[0], bad)


@pytest.mark.parametrize("path", ["contracts/market-v2/examples.json",
                                  "fixtures/synthetic/option-lifecycle/US-C.json"])
def test_reopen_checks_original_bytes(monkeypatch, path):
    pages = load("US-C").pages
    read = Path.read_bytes

    def altered(file):
        if file == ROOT / path:
            return read(file) + b" "
        return read(file)

    monkeypatch.setattr(Path, "read_bytes", altered)
    with pytest.raises(Rejected, match="ORIGINAL_MISMATCH"):
        verify("US-C", pages)


def test_scope_checked_before_originals(monkeypatch, tmp_path):
    monkeypatch.setattr(index, "_ROOT", tmp_path)
    for change, code in [({"live_enabled": True}, "CONFIG_UNSAFE"),
                         ({"allow_options": True}, "CONFIG_UNSAFE"),
                         ({"account_id": "B"}, "SCOPE_INVALID"),
                         ({"permitted": False}, "FORBIDDEN"),
                         ({"trusted_source": False}, "SOURCE_UNTRUSTED"),
                         ({"schema_version": "1.0.0"}, "VERSION_INVALID"),
                         ({}, "ORIGINAL_MISSING")]:
        with pytest.raises(Rejected, match=code):
            index.read_index(route="US-C", context=replace(CONTEXT, **change))
    with pytest.raises(Rejected, match="ROUTE_MISMATCH"):
        load("US-S")
