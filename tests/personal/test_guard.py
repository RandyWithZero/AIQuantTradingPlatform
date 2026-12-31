"""Synthetic protocol and wait records only. No fork, trace, Docker or target."""
import hashlib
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
        self.next_beat = 0

    def resume(self, tid, deliver=0):
        guard.trace(guard.SYSCALL, tid, 0, deliver)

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

    def stream(live, stopping, deadline):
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
                           lambda live, failed, end: guard.events(channel, 4, 5, live, failed),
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


@pytest.mark.parametrize("delay", ["select", "read", "before_resume", "renewed", "none"])
def test_original_release_deadline(monkeypatch, delay):
    now = 0.0
    channel = guard.Channel(hashlib.sha256(bytes(32)).hexdigest())
    trace = Mock()

    def select(fds, _, unused, timeout):
        nonlocal now
        if timeout and delay == "select":
            now = 1.1
        return (fds if timeout else [], [], [])

    def read(*_):
        nonlocal now
        if delay == "read":
            now = 1.1
        return b"0"*64 + b" " + b"a"*32 + b"\n"

    def arm_timer(*_):
        nonlocal now
        if delay in ("before_resume", "renewed"):
            now = 1.1

    monkeypatch.setattr(guard, "time", SimpleNamespace(monotonic=lambda: now, time_ns=lambda: 0))
    monkeypatch.setattr(guard, "remaining", lambda: 10)
    monkeypatch.setattr(guard, "secrets", SimpleNamespace(token_hex=lambda _: "a"*32))
    monkeypatch.setattr(guard, "select", SimpleNamespace(select=select))
    monkeypatch.setattr(guard, "os", SimpleNamespace(read=read, write=lambda fd, data: len(data)))
    monkeypatch.setattr(guard, "trace", trace)
    monkeypatch.setattr(guard, "signal", SimpleNamespace(ITIMER_REAL=0, setitimer=arm_timer))

    def release():
        nonlocal now
        end = channel.record("release", root=ROOT)
        if delay == "renewed":
            now = .5
        guard.start_target(channel, ROOT, end)

    if delay == "none":
        release()
        trace.assert_called_once_with(guard.SYSCALL, ROOT)
    else:
        with pytest.raises(RuntimeError, match="observer timeout"):
            release()
        trace.assert_not_called()
        if delay == "renewed":
            assert channel.sequence == 2 and channel.deadline == 1.5


@pytest.mark.parametrize("arrival", ["before_ack", "queued", "after_ack"])
def test_release_window(monkeypatch, arrival):
    handler = None
    channel = Journal()
    calls = []

    def install(sig, callback):
        nonlocal handler
        assert sig == signal.SIGUSR1
        handler = callback

    def ready(kind):
        assert kind == "ready"
        if arrival == "before_ack":
            handler(signal.SIGUSR1, None)
        calls.append("ack")

    def select(fds, *args):
        if len(fds) == 1:
            return ([8] if arrival == "queued" else [], [], [])
        assert calls == ["ack"]
        handler(signal.SIGUSR1, None)
        return ([8], [], [])

    monkeypatch.setattr(guard, "signal", SimpleNamespace(SIGUSR1=signal.SIGUSR1, signal=install))
    monkeypatch.setattr(guard, "select", SimpleNamespace(select=select))
    monkeypatch.setattr(guard, "os", SimpleNamespace(read=lambda *_: bytes([signal.SIGUSR1])))
    channel.record = ready
    channel.check = Mock()
    if arrival == "after_ack":
        guard.await_release(channel, 8)
        assert handler is guard.early_release
        channel.check.assert_called_once()
    else:
        with pytest.raises(RuntimeError, match="premature release"):
            guard.await_release(channel, 8)
        channel.check.assert_not_called()


@pytest.fixture
def observation(monkeypatch, tmp_path):
    # Use watch, inspect, validate, records, collect, persistence, stop and wait
    # together. Replace only the platform and pipe boundaries.
    image = "sha256:" + "b"*64
    secret = bytes(32)
    (tmp_path / "pair").write_bytes(secret)
    digest = hashlib.sha256(secret).hexdigest()
    source = hashlib.sha256(guard.Path(guard.__file__).read_bytes()).hexdigest()
    item = dict(
        Id=CID, Image=image, RestartCount=0, Path=ops.ENTRY[0], Args=ops.ENTRY[1:],
        State=dict(Status="running", StartedAt="original"),
        Config=dict(WorkingDir=ops.CWD, Hostname=CID[:12], OpenStdin=True, Tty=False,
                    Env=[f"{k}={v}" for k, v in dict(ops.SCOPE, PAIR_SHA256=digest).items()]),
        HostConfig=dict(AutoRemove=False, RestartPolicy=dict(Name="no"), NetworkMode="none",
                        PortBindings={}, PidMode="private", ReadonlyRootfs=True, Privileged=False,
                        CapAdd=[], Devices=[], CapDrop=["ALL"], SecurityOpt=["no-new-privileges"]),
        Mounts=[dict(Destination=path, RW=False, Type="bind") for path in ("/src", "/guard.py")])
    calls = []
    rows = [dict(guard.BINDING, event="armed", cid=CID, root=ROOT, guard=source),
            dict(event="ready"), dict(event="release", root=ROOT), dict(event="exec", tid=ROOT)]
    case = SimpleNamespace(calls=calls, rows=rows, fault="eof", switch=None, code=137,
                           attach=0, wait_error=False, deny_stop=False, late=False)
    clock = [0.0]

    def output(cmd, timeout):
        assert cmd[:-2] == ops.DOCKER + ["container"] and cmd[-1] == CID
        calls.append(cmd[-2])
        if cmd[-2] == "wait":
            if case.wait_error:
                raise OSError("wait lost")
            return str(case.code).encode()
        assert cmd[-2] == "inspect"
        copy = dict(item, State=item["State"].copy())
        if "wait" in calls or (case.switch == "exited" and len(calls) > 1):
            copy["State"].update(Status="exited", FinishedAt="done", ExitCode=case.code,
                                 OOMKilled=False, Error="")
        if len(calls) > 1:
            if case.switch == "id":
                copy["Id"] = "d"*64
            if case.switch == "time":
                copy["State"]["StartedAt"] = "later"
            if case.switch == "restart":
                copy["RestartCount"] = 1
        return json.dumps(copy).encode()

    def stop(cmd, **kwargs):
        assert cmd == ops.DOCKER + ["container", "kill", "--signal=KILL", CID]
        assert calls[-1] == "inspect" and kwargs["check"]
        calls.append("kill")
        if case.deny_stop:
            raise PermissionError("no stop")

    def attach(cmd, **kwargs):
        assert cmd == ops.DOCKER + ["attach", "--sig-proxy=false", CID]
        calls.append("attach")
        pipe = Mock()
        pipe.wait.return_value = pipe.poll.return_value = case.attach
        pipe.stdout.fileno.return_value = 8
        if case.fault == "epipe":
            # hello, armed, ready and release succeed. The exec ACK fails.
            pipe.stdin.flush.side_effect = [None]*4 + [BrokenPipeError("lost ACK pipe")]
        return pipe

    index = 0

    def read(fd, size):
        nonlocal index
        assert fd == 8
        if index < len(rows):
            row = rows[index]
            index += 1
            if case.late and index == 4:
                clock[0] = 1.6
            return json.dumps(dict(row, seq=index, challenge=f"{index:032x}")).encode() + b"\n"
        if index == len(rows):
            index += 1
            return {"short": b"{", "bad": b"!\n"}.get(case.fault, b"")
        return b""

    def ready(fds, *_):
        silent = index == len(rows) and case.fault == "silent"
        return ([] if silent else fds, [], [])

    def sync(_):
        if case.fault == "disk" and index == 4:
            raise OSError("journal unavailable")

    monkeypatch.setattr(ops, "os", SimpleNamespace(environ={}, getenv=lambda k, d: d,
                                                   read=read, fsync=sync))
    monkeypatch.setattr(ops, "time", SimpleNamespace(monotonic=lambda: clock[0], time_ns=lambda: 1))
    monkeypatch.setattr(ops, "select", SimpleNamespace(select=ready))
    monkeypatch.setattr(ops, "remaining", lambda: 10)
    monkeypatch.setattr(ops, "subprocess", SimpleNamespace(
        PIPE=-1, DEVNULL=-3, Popen=attach, check_output=output, run=stop,
        SubprocessError=ops.subprocess.SubprocessError))
    case.watch = lambda: ops.watch(tmp_path, CID, image, "console-run", "ops-run")
    case.log = lambda: [json.loads(line) for line in (tmp_path / "events.jsonl").read_text().splitlines()]
    return case


@pytest.mark.parametrize("fault,error", [
    ("silent", TimeoutError), ("late", TimeoutError), ("short", RuntimeError),
    ("eof", RuntimeError), ("bad", json.JSONDecodeError), ("epipe", BrokenPipeError),
    ("disk", OSError),
])
def test_watch_stops_same_instance_on_loss(observation, fault, error):
    case = observation
    case.fault = fault
    case.late = fault == "late"
    with pytest.raises(error):
        case.watch()
    assert case.calls == ["inspect", "attach", "inspect", "kill", "wait", "inspect"]
    if fault != "disk":
        end, failure = case.log()[-2:]
        assert end["event"] == "instance_exit" and end["code"] == 137
        assert failure["cause"] == error.__name__ and failure["stop"] == "kill_sent"
        assert failure["last_child"] == failure["network"] == "UNKNOWN"


@pytest.mark.parametrize("switch", ["exited", "time", "restart", "id"])
def test_silent_guard_stop_scope(observation, switch):
    case = observation
    case.fault = "silent"
    case.switch = switch
    with pytest.raises(TimeoutError, match="silent gate"):
        case.watch()
    assert case.calls[:3] == ["inspect", "attach", "inspect"]
    assert "kill" not in case.calls
    terminal = [r for r in case.log() if r["event"] == "instance_exit"]
    assert len(terminal) == int(switch == "exited")
    assert case.log()[-1]["terminal"] == ("recorded" if terminal else "UNKNOWN")


def test_watch_keeps_first_error_on_denied_stop(observation):
    case = observation
    case.deny_stop = True
    with pytest.raises(RuntimeError, match="incomplete observation"):
        case.watch()
    assert case.calls.count("kill") == 1
    assert case.log()[-1]["stop"] == "PermissionError"


@pytest.mark.parametrize("failed,code,attach,lost_wait", [
    (False, 0, 0, False), (True, 1, 1, False), (True, 0, 0, False),
    (False, 125, 0, False), (True, 1, 0, True),
])
def test_watch_captures_terminal_before_verdict(observation, failed, code, attach, lost_wait):
    case = observation
    case.code, case.attach, case.wait_error = code, attach, lost_wait
    case.rows.extend([dict(event="exit", tid=ROOT, code=int(failed)),
                      dict(event="drained", failed=failed)])
    if failed or code:
        with pytest.raises(RuntimeError, match="failed observation"):
            case.watch()
        assert case.log()[-1]["failed_drain"] is failed
        assert case.log()[-1]["attach_code"] == attach
    else:
        case.watch()
    assert case.calls == ["inspect", "attach", "wait", "inspect"]
    end, = [r for r in case.log() if r["event"] == "instance_exit"]
    assert end == dict(event="instance_exit", cid=CID, started="original", finished="done",
                       code=code, wait_code=None if lost_wait else code, oom=False, error=False)
