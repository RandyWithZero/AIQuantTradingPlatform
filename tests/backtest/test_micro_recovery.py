"""Point-in-time corrections and buy-boundary recovery on the original tapes."""

import json
from dataclasses import replace
from datetime import timedelta
from hashlib import sha256

import pytest

from backend.backtest import micro
from backend.backtest.micro import bar_at, replay, sample
from backend.backtest.recovery import correction, main, resume, save_after_buy

MS = timedelta(milliseconds=1)


@pytest.fixture(params=("US-S", "HK-S"))
def route(request):
    return request.param


def test_first_signal_source_bytes():
    # Independently pinned U2 inputs. No tape hash, future rows or recovery metadata.
    expected = (
        b'["trend-2-v1","US-S",{"currency":"USD","size":10,"tick":1},'
        b'"U2","2026-03-06T14:32:00.002000+00:00",['
        b'{"available":"2026-03-06T14:31:00.002000+00:00","closed":true,"depth":1000,'
        b'"id":"U1","kind":"B","price":9900,"received":"2026-03-06T14:31:00.001000+00:00",'
        b'"revises":null,"revision":1,"source":"2026-03-06T14:31:00+00:00","suspended":false},'
        b'{"available":"2026-03-06T14:32:00.002000+00:00","closed":true,"depth":1000,'
        b'"id":"U2","kind":"B","price":10000,"received":"2026-03-06T14:32:00.001000+00:00",'
        b'"revises":null,"revision":1,"source":"2026-03-06T14:32:00+00:00","suspended":false}]]'
    )
    result = replay("US-S", (*sample("US-S"), correction("US-S")))
    assert result.points[1].source_hash == sha256(expected).hexdigest()


def test_correction_clock(route):
    tape = sample(route)
    b = tape[1]
    r = correction(route)
    assert r.source == b.source
    for order in ((b, r), (r, b, r)):
        for at in (b.available, r.received, r.available - MS):
            assert bar_at(b.id, order, at) == b
        for at in (r.available, r.available + MS):
            assert bar_at(b.id, order, at) == r
    # Check the three clocks independently, including contradictory timestamps.
    for name in ("source", "received", "available"):
        changed = replace(r, **{name: r.available + MS})
        assert bar_at(b.id, (changed, b), r.available) == b


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_fixed_next_decision(route, offset):
    tape = sample(route)
    r = replace(correction(route), available=tape[3].available + offset * MS)
    original = replay(route, tape)
    result = replay(route, (r, *tape))
    assert result.points[:3] == original.points[:3]
    assert save_after_buy(route, (r, *tape)) == save_after_buy(route, tape[:3])
    fourth = result.points[3]
    if offset > 0:
        assert result == original
        assert fourth.signal == 0
        assert len(result.trades) == 2
    else:
        assert fourth.basis == (r, tape[3])
        assert fourth.source_hash != original.points[3].source_hash
        assert fourth.signal is None
        assert result.trades == original.trades[:1]


def test_revision_identity_and_quality(route):
    tape = sample(route)
    original = replay(route, tape)
    r = replace(correction(route), price=tape[1].price)
    revised = replay(route, (*tape, r))
    assert revised.trades == original.trades
    assert revised.points[3].source_hash != original.points[3].source_hash
    newer = replace(r, id=r.id + "b", revision=3, closed=False, available=r.available + MS)
    bad = replay(route, (newer, r, *tape))
    assert bad.points[3].reason == "NOT_CLOSED"
    assert bad.trades == original.trades[:1]
    with pytest.raises(ValueError, match="conflicting bar revision"):
        replay(route, (*tape, r, replace(r, id="other")))
    with pytest.raises(ValueError, match="incomplete bar history"):
        replay(route, (*tape, newer))


@pytest.mark.parametrize("revised", [False, True])
def test_restart_from_buy_only_processes_suffix(route, revised, monkeypatch):
    tape = sample(route)
    extra = (correction(route),) if revised else ()
    continuous = replay(route, tape + extra)
    checkpoint = save_after_buy(route, tape[:3])
    calls = []
    estimate = micro.estimate

    def observe(decision, quote, *args):
        calls.append(quote.id)
        return estimate(decision, quote, *args)

    monkeypatch.setattr(micro, "estimate", observe)
    size, cash, final = (10, 898880, 1001760) if route == "US-S" else (100, 898900, 1007800)
    for incoming in (tape[3:] + extra, (*tape, tape[2], tape[2], *extra)):
        calls.clear()
        recovered = resume(route, checkpoint, incoming)
        assert calls == ([] if revised else [tape[4].id])
        assert recovered == continuous
        assert len(recovered.points) == 5
        for p, q in zip(recovered.points, continuous.points, strict=True):
            assert p.source_hash == q.source_hash
            assert len(bytes.fromhex(p.source_hash)) == 32
            assert (p.signal, p.trade, p.cash, p.shares, p.fees) == (
                q.signal, q.trade, q.cash, q.shares, q.fees)
        assert [p.signal for p in recovered.points] == [None, size, None, None if revised else 0, None]
        assert [p.cash for p in recovered.points] == [1000000, 1000000, cash, cash, cash if revised else final]
        assert [p.shares for p in recovered.points] == [0, 0, size, size, size if revised else 0]
        assert [p.fees for p in recovered.points] == [0, 0, 100, 100, 100 if revised else 200]
        assert [t.shares for t in recovered.trades] == ([size] if revised else [size, -size])


@pytest.mark.parametrize("point_delta,trade_delta", [(1, 1), (1, 0), (0, 1)])
def test_reject_rechecksummed_buy_cash(route, point_delta, trade_delta, monkeypatch):
    tape = sample(route)
    _, state = json.loads(save_after_buy(route, tape[:3]))
    buy = state["points"][-1]
    expected = 898880 if route == "US-S" else 898900
    assert buy["cash"] == buy["trade"]["cash"] == expected
    buy["cash"] += point_delta
    buy["trade"]["cash"] += trade_delta
    payload = json.dumps(state, sort_keys=True, separators=(",", ":")).encode()
    checkpoint = json.dumps([sha256(payload).hexdigest(), state]).encode()

    def suffix():
        pytest.fail("read the next event before rejecting inconsistent cash")
        yield from tape[3:]

    def unexpected_estimate(*args, **kwargs):
        pytest.fail("re-estimated a fill during cash validation")

    monkeypatch.setattr(micro, "estimate", unexpected_estimate)
    with pytest.raises(ValueError, match="inconsistent buy cash"):
        resume(route, checkpoint, suffix())


def test_known_before_buy_survives_restart(route):
    tape = sample(route)
    r = replace(correction(route), received=tape[2].source, available=tape[2].available)
    snapshot = save_after_buy(route, (*tape[:3], r))
    result = resume(route, snapshot, tape[3:])
    assert result == replay(route, (*tape, r))
    assert result.points[1].basis[-1] == tape[1]
    assert result.points[3].basis[0] == r
    with pytest.raises(ValueError, match="committed prefix"):
        resume(route, save_after_buy(route, tape[:3]), (*tape[3:], r))


def test_fail_closed_and_benchmark(route):
    tape = sample(route)
    snapshot = save_after_buy(route, tape, benchmark=True)
    assert resume(route, snapshot, tape[3:], benchmark=True) == replay(route, tape, benchmark=True)
    with pytest.raises(ValueError, match="different experiment"):
        resume(route, snapshot, tape)
    snapshot = save_after_buy(route, tape)
    with pytest.raises(ValueError, match="different experiment"):
        resume(route, snapshot, tape, cost=2)
    with pytest.raises(ValueError, match="different experiment"):
        resume("HK-S" if route == "US-S" else "US-S", snapshot, tape)
    with pytest.raises(ValueError, match="conflicting event id"):
        resume(route, snapshot, (replace(tape[2], price=2000), *tape[3:]))
    damaged = snapshot.replace(b'"fees":100', b'"fees":101')
    assert damaged != snapshot
    with pytest.raises(ValueError, match="checksum"):
        resume(route, damaged, tape)
    with pytest.raises(ValueError, match="no completed buy"):
        save_after_buy(route, (*tape[:2], replace(tape[2], depth=0)))


def test_report(capsys):
    main()
    report = capsys.readouterr().out
    assert report.count("resume OK") == 8
    assert "US-S corrected basis ['U2r2', 'U4'] fills 1 cash_minor 898880 shares 10 fees_minor 100" in report
    assert "HK-S late basis ['H2', 'H4'] fills 2 cash_minor 1007800 shares 0 fees_minor 200" in report
