"""Synthetic protocol and wait records only. No fork, trace, Docker or target."""
from io import BytesIO
import json
import signal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ops.personal import guard, observe_guard as ops

CID = "a" * 64
ROOT, CHILD = 12, 13


class Journal:
    def __init__(self, loss=None):
        self.loss = loss
        self.rows = []

    def record(self, kind, **fields):
        if kind == self.loss:
            raise TimeoutError("missing independent ACK")
        self.rows.append((kind, fields))

    def check(self):
        self.record("pulse")


def test_no_takeover_no_release_or_target():
    channel = Journal("armed")
    release, stream, stop = Mock(), Mock(), Mock()
    with pytest.raises(TimeoutError):
        guard.supervise(channel, CID, ROOT, release, stream, stop)
    release.assert_not_called()
    stream.assert_not_called()
    stop.assert_called_once_with({ROOT})
    assert channel.rows == []


def test_loss_during_idle_terminates_all_without_drain():
    channel = Journal("pulse")
    stop = Mock()

    def stream(live, stopping):
        yield "exec", dict(tid=ROOT)
        yield "birth", dict(tid=CHILD, parent=ROOT)
        channel.check()
        pytest.fail("continued after loss")

    with pytest.raises(TimeoutError):
        guard.supervise(channel, CID, ROOT, lambda: None, stream, stop)
    stop.assert_called_once_with({ROOT, CHILD})
    assert [kind for kind, _ in channel.rows] == ["armed", "release", "exec", "birth"]


@pytest.mark.parametrize("attempt", [False, True])
def test_parent_first_waits_for_last_child(monkeypatch, attempt):
    channel = Journal()
    terminated = []
    calls = []

    def stopped(sig, event=0):
        return (event << 16) | (sig << 8) | 0x7f

    # Initial child stop arrives before the fork notification.
    waits = iter([(ROOT, stopped(signal.SIGTRAP, 4)), (CHILD, stopped(signal.SIGSTOP)),
                  (ROOT, stopped(signal.SIGTRAP, 1)), (ROOT, 0),
                  (CHILD, stopped(signal.SIGTRAP | 0x80)),
                  (CHILD, signal.SIGKILL if attempt else 0)])

    def wait(pid, flags):
        assert (pid, flags) == (-1, guard.WALL | guard.os.WNOHANG)
        row = next(waits, None)
        if row is None:
            raise ChildProcessError
        return row

    def trace(op, tid, address=0, data=0):
        if op == guard.GETEVENTMSG:
            data._obj.value = CHILD
        else:
            assert op == guard.SYSCALL
            calls.append(tid)

    def syscall(tid):
        assert tid == CHILD and channel.rows[-2] == ("exit", dict(tid=ROOT, code=0))
        if attempt:
            return "network", dict(tid=tid, call="connect")

    monkeypatch.setattr(guard, "os", SimpleNamespace(waitpid=wait, read=lambda *_: b"",
                        WNOHANG=guard.os.WNOHANG, WIFEXITED=guard.os.WIFEXITED,
                        WIFSIGNALED=guard.os.WIFSIGNALED, WIFSTOPPED=guard.os.WIFSTOPPED,
                        WSTOPSIG=guard.os.WSTOPSIG, waitstatus_to_exitcode=guard.os.waitstatus_to_exitcode))
    monkeypatch.setattr(guard, "select", SimpleNamespace(select=lambda *_: ([], [], [])))
    monkeypatch.setattr(guard, "trace", trace)
    monkeypatch.setattr(guard, "syscall_event", syscall)
    code = guard.supervise(channel, CID, ROOT, lambda: None,
                           lambda live, failed: guard.events(channel, 4, 5, live, failed),
                           lambda live: terminated.append(live.copy()))
    assert code == int(attempt)
    assert [row["tid"] for kind, row in channel.rows if kind == "exit"] == [ROOT, CHILD]
    assert channel.rows[-1] == ("drained", dict(failed=attempt))
    assert calls.count(CHILD) == (1 if attempt else 2)
    if attempt:
        assert terminated[0] == {CHILD}
        assert ("network", dict(tid=CHILD, call="connect")) in channel.rows
    else:
        assert not terminated


@pytest.mark.parametrize("change", [{"cid": "f"*64}, {"revision": "old"},
                                    {"argv": ["node"]}, {"guard": "wrong"}])
def test_observer_rejects_wrong_binding_before_ack(monkeypatch, change):
    monkeypatch.setattr(ops, "remaining", lambda: 10)
    row = dict(guard.BINDING, cid=CID, root=ROOT, guard="digest", event="armed",
               seq=1, challenge="0"*32)
    row.update(change)
    pipe = SimpleNamespace(stdin=BytesIO(), stdout=[json.dumps(row).encode()])
    with pytest.raises(RuntimeError, match="wrong binding"):
        ops.collect(pipe, None, CID, bytes(32), "digest", pipe.stdout)
    assert pipe.stdin.getvalue().splitlines() == [b"0"*64 + b" " + CID.encode()]


def test_no_ack_before_durable_write(monkeypatch):
    monkeypatch.setattr(ops, "remaining", lambda: 10)
    monkeypatch.setattr(ops, "persist", Mock(side_effect=OSError("lost journal")))
    row = dict(guard.BINDING, cid=CID, root=ROOT, guard="digest", event="armed",
               seq=1, challenge="0"*32)
    pipe = SimpleNamespace(stdin=BytesIO(), stdout=[json.dumps(row).encode()])
    with pytest.raises(OSError, match="lost journal"):
        ops.collect(pipe, None, CID, bytes(32), "digest", pipe.stdout)
    assert pipe.stdin.getvalue().count(b"\n") == 1


@pytest.mark.parametrize("incoming", [None, b"", b"0"*64 + b" " + CID.encode() + b"\n"])
def test_missing_or_unpaired_attach(monkeypatch, incoming):
    monkeypatch.setattr(guard, "remaining", lambda: 10)
    monkeypatch.setattr(guard, "select", SimpleNamespace(
        select=lambda *_: ([] if incoming is None else [0], [], [])))
    monkeypatch.setattr(guard, "os", SimpleNamespace(read=lambda *_: incoming))
    with pytest.raises(RuntimeError, match="observer"):
        guard.hello(guard.Channel("a"*64))


def test_silent_attach_after_release(monkeypatch):
    # A docker stdin kept open after observer death supplies no fresh response.
    channel = guard.Channel("f"*64)
    monkeypatch.setattr(guard, "remaining", lambda: 10)
    monkeypatch.setattr(guard, "select", SimpleNamespace(select=lambda *_: ([], [], [])))
    monkeypatch.setattr(guard, "os", SimpleNamespace(write=lambda fd, data: len(data)))
    with pytest.raises(RuntimeError, match="observer timeout"):
        channel.check()
    assert channel.sequence == 1


def test_observer_rejects_early_drain(monkeypatch):
    monkeypatch.setattr(ops, "remaining", lambda: 10)
    persisted = Mock()
    monkeypatch.setattr(ops, "persist", persisted)
    events = [
        dict(guard.BINDING, event="armed", cid=CID, root=ROOT, guard="digest"),
        dict(event="ready"), dict(event="release", root=ROOT), dict(event="exec", tid=ROOT),
        dict(event="birth", parent=ROOT, tid=CHILD), dict(event="exit", tid=ROOT, code=0),
        dict(event="drained", failed=False),
    ]
    rows = [json.dumps(dict(row, seq=n, challenge=f"{n:032x}")).encode()
            for n, row in enumerate(events, 1)]
    pipe = SimpleNamespace(stdin=BytesIO(), stdout=rows)
    with pytest.raises(RuntimeError, match="incomplete tree"):
        ops.collect(pipe, None, CID, bytes(32), "digest", pipe.stdout)
    assert persisted.call_count == 6
    assert pipe.stdin.getvalue().count(b"\n") == 7  # hello plus ACKs through parent exit


@pytest.mark.parametrize("status,started,restarts,stop", [
    ("running", "original", 0, True), ("exited", "original", 0, False),
    ("running", "later", 0, False), ("running", "original", 1, False),
])
def test_silent_guard_stop_scope(monkeypatch, status, started, restarts, stop):
    snapshot = {"State": {"Status": status, "StartedAt": started}, "RestartCount": restarts}
    inspect = Mock(return_value=snapshot)
    run = Mock()
    monkeypatch.setattr(ops, "inspect", inspect)
    monkeypatch.setattr(ops, "subprocess", SimpleNamespace(run=run, DEVNULL=-3))
    monkeypatch.setattr(ops, "select", SimpleNamespace(select=lambda *_: ([], [], [])))
    with pytest.raises(TimeoutError, match="silent gate"):
        next(ops.records(SimpleNamespace(stdout=BytesIO())))
    ops.stop_silent(CID, "original")
    inspect.assert_called_once_with(CID)
    if stop:
        run.assert_called_once_with(ops.DOCKER + ["container", "kill", "--signal=KILL", CID],
                                    check=True, timeout=5, stdout=-3)
    else:
        run.assert_not_called()
