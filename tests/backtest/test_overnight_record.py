"""Offline evidence for the fixed overnight-v1 inputs. No process or network access."""

import json
from dataclasses import asdict, replace
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.backtest import overnight_record as record
from backend.backtest.overnight import schedule


def fingerprint(value):
    def utc(at):
        return at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    return sha256(json.dumps(value, default=utc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read_lines(capsys):
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def test_plan_and_repeated_runs(capsys):
    with patch.object(record, "replay", wraps=record.replay) as replay:
        record.main()
        assert replay.call_count == 16
    plan, *attempts, end = read_lines(capsys)
    manifest = plan["manifest"]
    experiment = fingerprint(manifest)
    assert plan["kind"] == "plan" and plan["experiment"] == experiment
    assert end == {"kind": "match", "pairs": 8, "experiment": experiment}
    assert manifest["strategy"] == "trend-2-v1" and manifest["seed"] == 129
    assert manifest["initial_cash_minor"] == 1000000 and manifest["initial_shares"] == 0
    assert manifest["parameters"] == {"closed_bars": 2, "long_if": "second > first",
                                      "long_shares": "market.size", "otherwise_shares": 0,
                                      "reset_window": "new UTC date"}
    assert manifest["books"] == ["strategy", "hold"] and manifest["attempts"] == 2
    assert manifest["benchmark"] == "buy market.size after first two closed bars and hold"
    assert manifest["cost"] == {"multiple": 1, "half_spread_ticks": 1, "slippage_ticks": 1,
                                "fee_minor_per_fill": 100}
    root = Path(__file__).resolve().parents[2] / "backend/backtest"
    files = {name: sha256((root / name).read_bytes()).hexdigest()
             for name in ("micro.py", "overnight.py", "overnight_record.py")}
    assert manifest["files_sha256"] == files and manifest["code_sha256"] == fingerprint(files)
    assert len(attempts) == 16
    for route, currency, size, tick in (("US-S", "USD", 10, 1), ("HK-S", "HKD", 100, 5)):
        assert manifest["markets"][route] == {"currency": currency, "size": size, "tick": tick}
        tape = schedule(route)
        for case, events in (("full", tape), ("missing-open", tape[:4] + tape[5:])):
            key = f"{route}/{case}"
            entry = manifest["inputs"][key]
            assert entry["events"] == len(events)
            assert entry["sha256"] == fingerprint({"route": route, "events": list(map(asdict, events))})
            for book in ("strategy", "hold"):
                a, b = [r for r in attempts if r["case"] == key and r["book"] == book]
                assert a["kind"] == b["kind"] == "attempt"
                assert a["experiment"] == b["experiment"] == experiment
                assert (a["attempt"], b["attempt"]) == (1, 2)
                rows = a["rows"]
                assert rows == b["rows"] and len(rows) == 9
                assert a["trace_sha256"] == b["trace_sha256"] == fingerprint(rows)
                signals = [(r["event"], r["signal"]) for r in rows if r["signal"] is not None]
                expected = [(route[0] + "2", size)]
                if book == "strategy":
                    expected.append((route[0] + "7", 0))
                assert signals == expected
                for i, row in enumerate(rows):
                    if i == 4 and case == "missing-open":
                        assert row["reason"] == "MISSING" and row["source_hash"] is None
                    else:
                        assert row["reason"] is None and len(bytes.fromhex(row["source_hash"])) == 32


@pytest.mark.parametrize("route", ["US-S", "HK-S"])
def test_full_input_hash_stays_out_of_earlier_evidence(route):
    tape = schedule(route)
    changed = (*tape[:-1], replace(tape[-1], price=tape[-1].price * 2))
    assert record.input_hash(route, tape) != record.input_hash(route, changed)
    for book in ("strategy", "hold"):
        original = record.trace(route, tape, book)
        other = record.trace(route, changed, book)
        assert original[:-1] == other[:-1]
        assert original[-1]["source_hash"] != other[-1]["source_hash"]


@pytest.mark.parametrize("field,value", [("signal", 0), ("signal", 10.0), ("source_hash", "a" * 64)])
def test_first_difference_stops_without_match(field, value, monkeypatch, capsys):
    replay = record.replay
    calls = 0

    def drift(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = replay(*args, **kwargs)
        if calls == 2:
            points = list(result.points)
            points[1] = replace(points[1], **{field: value})
            return replace(result, points=tuple(points))
        return result

    monkeypatch.setattr(record, "replay", drift)
    with pytest.raises(ValueError, match="US-S/full/strategy attempt 2 at U2: replay mismatch"):
        record.main()
    assert calls == 2
    assert [r["kind"] for r in read_lines(capsys)] == ["plan", "attempt", "attempt"]


def test_missing_evidence_cannot_pass_as_repeatable():
    slots = schedule("HK-S")
    rows = record.trace("HK-S", slots, "hold")
    present = {slot.id for slot in slots}
    with pytest.raises(ValueError, match="incomplete trace"):
        record.verify("hold", slots, present, rows[:-1], None)
    rows[1]["source_hash"] = None
    with pytest.raises(ValueError, match="H2: missing evidence"):
        record.verify("hold", slots, present, rows, rows)
