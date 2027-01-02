"""Recovery at the first close of the two fixed nine-point stock tapes."""

import io
import json
import sys
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from unittest.mock import patch

import pytest

from backend.backtest import micro, overnight_recovery as recovery
from backend.backtest.overnight import replay, schedule


@pytest.fixture(params=["US-S", "HK-S"])
def route(request):
    return request.param


@pytest.mark.parametrize("missing", [False, True])
def test_close_resume(route, missing, monkeypatch):
    tape = schedule(route)
    monday = tape[5:] if missing else tape[4:]
    expected = {name: replay(route, tape[:4] + monday, benchmark=hold)
                for name, hold in recovery.BOOKS.items()}
    checkpoint = recovery.save_close(route)
    _, state = json.loads(checkpoint)
    assert state["header"]["cursor"] == tape[3].id
    saved = datetime.fromisoformat(state["header"]["saved_at"])
    close = datetime.fromisoformat("2026-03-06T21:00:00Z" if route == "US-S"
                                   else "2026-03-06T08:00:00Z")
    assert tape[3].available < close < saved < tape[4].source
    assert all(len(points) == 4 for points in state["books"].values())

    calls = []
    estimate = micro.estimate

    def observe(decision, quote, *args):
        calls.append((decision.id, quote.id))
        return estimate(decision, quote, *args)

    monkeypatch.setattr(micro, "estimate", observe)
    size, cash, loss, peak = ((10, 898880, 20000, 1008880) if route == "US-S"
                              else (100, 898900, 25000, 1008900))
    # Re-deliver the buy, last mark and sell quote, including in reverse order.
    for incoming in (monday, (*tape[:4], *tape[2:4], *monday[::-1], tape[7], tape[7])):
        calls.clear()
        books = recovery.resume(route, checkpoint, incoming)
        assert calls == [(tape[6].id, tape[7].id)]
        assert set(books) == {"strategy", "hold"}
        for name, restored in books.items():
            hold = name == "hold"
            reference = expected[name]
            recovery.compare(route, name, restored, reference)
            assert len(restored.points) == 9
            for p, q in zip(restored.points, reference.points, strict=True):
                assert (p.signal, p.source_hash, p.trade, p.cash, p.shares, p.fees, p.equity) == (
                    q.signal, q.source_hash, q.trade, q.cash, q.shares, q.fees, q.equity)
            assert [p.fees for p in restored.points] == [0, 0] + [100] * 5 + [100 if hold else 200] * 2
            assert [t.shares for t in restored.trades] == ([size] if hold else [size, -size])
            assert restored.points[5].basis == (tape[5],)
            assert restored.points[6].basis == tape[5:7]
            for p in restored.points[2:7]:
                assert (p.cash, p.shares) == (cash, size)
            opening = restored.points[4]
            if missing:
                assert opening.reason == "MISSING"
                assert opening.equity is opening.source_hash is None
                assert restored.drawdown is restored.worst is None
            else:
                assert opening.equity == peak - loss
                assert restored.drawdown == Decimal(loss) / peak
                assert restored.worst.peak == tape[3].available
                assert restored.worst.trough == tape[4].available
            assert restored.profit == reference.profit is not None


def test_only_first_day_is_committed(route, monkeypatch):
    tape = schedule(route)
    checkpoint = recovery.save_close(route)
    altered = tape[:4] + tuple(replace(e, price=e.price * 2) for e in tape[4:])
    monkeypatch.setattr(recovery, "schedule", lambda _: altered)
    assert recovery.save_close(route) == checkpoint
    changed = recovery.resume(route, checkpoint, altered[4:])
    for name, hold in recovery.BOOKS.items():
        original = replay(route, tape, benchmark=hold)
        assert changed[name].points[:4] == original.points[:4]
        assert changed[name].points[4].equity != original.points[4].equity


def test_compare_rejects_an_incomplete_tape_or_a_changed_source(route):
    result = replay(route, schedule(route))
    short = replace(result, points=result.points[:-1])
    with pytest.raises(ValueError, match="incomplete replay"):
        recovery.compare(route, "strategy", short, short)
    bad = replace(result.points[3], source_hash="changed")
    changed = replace(result, points=(*result.points[:3], bad, *result.points[4:]))
    with pytest.raises(ValueError, match="mismatch at point 4"):
        recovery.compare(route, "strategy", changed, result)


def test_conflicts_and_configuration(route):
    tape = schedule(route)
    checkpoint = recovery.save_close(route)
    other = "HK-S" if route == "US-S" else "US-S"
    with pytest.raises(ValueError, match="wrong session"):
        recovery.resume(other, checkpoint, ())
    with pytest.raises(ValueError, match="wrong session"):
        recovery.resume(route, checkpoint, (), cost=2)
    with pytest.raises(ValueError, match="conflicting event id"):
        recovery.resume(route, checkpoint, (replace(tape[3], price=12000),))
    with pytest.raises(ValueError, match="backfill"):
        recovery.resume(route, checkpoint, (replace(tape[3], id=tape[4].id),))
    with pytest.raises(ValueError, match="checksum"):
        recovery.resume(route, checkpoint.replace(b'"fees":100', b'"fees":101'), ())


def assert_rejected_before_suffix(route, state, *, cost=1, match="invalid|unexpected"):
    payload = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    damaged = json.dumps([sha256(payload).hexdigest(), state]).encode()

    def unexpected():
        pytest.fail("read next session before validating both books")
        yield from ()

    with patch.object(micro, "estimate", wraps=micro.estimate) as estimate:
        with pytest.raises(ValueError, match=match):
            recovery.resume(route, damaged, unexpected(), cost=cost)
        estimate.assert_not_called()


@pytest.mark.parametrize("book", ["strategy", "hold"])
@pytest.mark.parametrize("field", ["source_hash", "signal", "fees", "shares", "cash", "equity"])
def test_corrupt_prefix_rejected_before_suffix(route, book, field):
    _, state = json.loads(recovery.save_close(route))
    points = state["books"][book]
    if field == "cash":
        # Internally consistent balances, but one cent above initial minus the fill and fee.
        points[2]["trade"]["cash"] += 1
        for p in points[2:]:
            p["cash"] += 1
            p["equity"] += 1
    else:
        points[-1][field] = "bad" if field == "source_hash" else 1
    assert_rejected_before_suffix(route, state)


@pytest.mark.parametrize("book", ["strategy", "hold"])
@pytest.mark.parametrize("path", [
    (1, "signal"), (3, "cash"), (3, "shares"), (3, "fees"), (3, "equity"),
    (2, "trade", "shares"), (2, "trade", "price"), (2, "trade", "spread"),
    (2, "trade", "slippage"), (2, "trade", "fee"), (2, "trade", "cash"),
    (1, "basis", 0, "price"), (1, "basis", 0, "depth"), (1, "basis", 1, "revision"),
])
def test_equal_float_rejected_before_suffix(route, book, path):
    _, state = json.loads(recovery.save_close(route))
    record = state["books"][book]
    for key in path[:-1]:
        record = record[key]
    field = path[-1]
    record[field] = float(record[field])
    assert_rejected_before_suffix(route, state, match="invalid session integer")


@pytest.mark.parametrize("book", ["strategy", "hold"])
def test_integer_zero_and_equal_booleans(route, book):
    checkpoint = recovery.save_close(route, cost=0)
    restored = recovery.resume(route, checkpoint, schedule(route)[4:], cost=0)[book]
    first, _, purchase, _ = restored.points[:4]
    for value in (first.shares, first.fees, purchase.fees, purchase.trade.spread,
                  purchase.trade.slippage, purchase.trade.fee):
        assert type(value) is int and value == 0

    _, state = json.loads(checkpoint)
    points = state["books"][book]
    for record, field in ((points[0], "shares"), (points[0], "fees"), (points[2], "fees"),
                          (points[2]["trade"], "spread"), (points[2]["trade"], "slippage"),
                          (points[2]["trade"], "fee"), (points[1]["basis"][0], "revision")):
        original = record[field]
        assert type(original) is int and original in (0, 1)
        record[field] = bool(original)
        assert_rejected_before_suffix(route, state, cost=0, match="invalid session integer")
        record[field] = original


@pytest.mark.parametrize("missing", [False, True])
def test_exit_quote_rejected_once(route, missing):
    tape = schedule(route)
    quote = tape[7]
    bad = (replace(quote, price=None) if missing else
           replace(quote, available=quote.available + timedelta(milliseconds=1)))
    suffix = (*tape[4:7], bad, bad, tape[8])
    restored = recovery.resume(route, recovery.save_close(route), suffix)["strategy"]
    assert restored == replay(route, tape[:4] + suffix)
    assert restored.points[7].reason == ("INVALID_PRICE" if missing else "NOT_VISIBLE")
    assert len(restored.trades) == 1
    assert restored.points[-1].fees == 100
    assert restored.worst is None


def test_command(capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["overnight_recovery"])
    recovery.main()
    out = capsys.readouterr().out
    assert out.count("9/9 match") == 8
    assert out.count("max_drawdown=NA peak=NA trough=NA") == 4
    assert out.count("max_drawdown=1.982396%") == out.count("max_drawdown=2.477946%") == 2

    monkeypatch.setattr(sys, "argv", ["overnight_recovery", "--save", "HK-S"])
    recovery.main()
    data = capsys.readouterr().out.encode()
    assert data.strip() == recovery.save_close("HK-S")
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
    monkeypatch.setattr(sys, "argv", ["overnight_recovery", "--resume", "HK-S", "--missing-open"])
    recovery.main()
    out = capsys.readouterr().out
    assert out.count("resumed") == 2
    assert out.count("equity NA source NA MISSING") == 2
