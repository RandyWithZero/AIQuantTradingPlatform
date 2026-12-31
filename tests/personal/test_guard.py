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
    monkeypatch.setattr(ops, "secrets", SimpleNamespace(token_hex=lambda _: "b"*32))
    persisted = Mock()
    monkeypatch.setattr(ops, "persist", persisted)
    events = [
        dict(guard.BINDING, event="armed", cid=CID, root=ROOT, guard="digest"),
        dict(event="ready"), dict(event="pulse"),
        dict(event="release", root=ROOT, pulse_ack=f"{3:032x}." + "b"*32),
        dict(event="exec", tid=ROOT),
        dict(event="birth", parent=ROOT, tid=CHILD), dict(event="exit", tid=ROOT, code=0),
        dict(event="drained", failed=False),
    ]
    rows = [json.dumps(dict(row, seq=n, challenge=f"{n:032x}")).encode()
            for n, row in enumerate(events, 1)]
    pipe = SimpleNamespace(stdin=BytesIO(), stdout=rows)
    with pytest.raises(RuntimeError, match="incomplete tree"):
        ops.collect(pipe, None, CID, bytes(32), "digest", pipe.stdout)
    assert persisted.call_count == 7
    assert pipe.stdin.getvalue().count(b"\n") == 8  # hello plus ACKs through parent exit


@pytest.mark.parametrize("delay", ["select", "read", "before_resume", "renewed", "none"])
def test_original_release_deadline(monkeypatch, delay):
    now = 0.0
    channel = guard.Channel(hashlib.sha256(bytes(32)).hexdigest())
    channel.pulse_ack = "b"*32 + "." + "c"*32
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


@pytest.mark.parametrize("arrival,error", [
    ("ready_ack", "premature release"),
    ("before_pulse", "premature release"),
    ("queued_before_pulse", "premature release"),
    ("pulse_ack", "premature release"),
    ("wrong_ack", "out of sequence"),
    ("bare_ack", "invalid first pulse ACK"),
    ("queued_at_ack", "premature release"),
    ("after_ack", None),
])
def test_release_window(monkeypatch, arrival, error):
    # Keep the production heartbeat clock, challenge validation and release
    # path. Only the descriptors, signal delivery and target are synthetic.
    handler = None
    now = 0.0
    channel = guard.Channel(hashlib.sha256(bytes(32)).hexdigest())
    sent = []
    stream = Mock(return_value=[("exec", dict(tid=ROOT)), ("exit", dict(tid=ROOT, code=0))])
    stop = Mock()

    def install(sig, callback):
        nonlocal handler
        assert sig == signal.SIGUSR1
        handler = callback

    def write(fd, data):
        assert fd == 1
        sent.append(json.loads(data))
        return len(data)

    def read(fd, size):
        if fd == 8:
            return bytes([signal.SIGUSR1])
        assert fd == 0
        kind = sent[-1]["event"]
        if (kind, arrival) in (("ready", "ready_ack"), ("pulse", "pulse_ack")):
            handler(signal.SIGUSR1, None)
        reply = sent[-1]["challenge"]
        if kind == "pulse" and arrival == "wrong_ack":
            reply = sent[-2]["challenge"]
        if kind == "pulse" and arrival != "bare_ack":
            reply += "." + "b"*32
        return b"0"*64 + b" " + reply.encode() + b"\n"

    def select(fds, _, unused, timeout):
        nonlocal now
        if fds == [0]:
            return ([0] if timeout else [], [], [])
        if fds == [8]:
            return ([8] if arrival == "queued_at_ack" else [], [], [])
        assert fds == [8, 0]
        if sent[-1]["event"] == "ready":
            if arrival == "before_pulse":
                handler(signal.SIGUSR1, None)
            if arrival == "queued_before_pulse":
                return ([8], [], [])
            assert timeout == guard.HEARTBEAT
            now += timeout
            return ([], [], [])
        assert sent[-1]["event"] == "pulse" and now == guard.HEARTBEAT
        handler(signal.SIGUSR1, None)
        return ([8], [], [])

    monkeypatch.setattr(guard, "remaining", lambda: 10)
    monkeypatch.setattr(guard, "time", SimpleNamespace(monotonic=lambda: now, time_ns=lambda: 0))
    monkeypatch.setattr(guard, "secrets", SimpleNamespace(token_hex=lambda _: f"{len(sent):032x}"))
    monkeypatch.setattr(guard, "signal", SimpleNamespace(SIGUSR1=signal.SIGUSR1, signal=install))
    monkeypatch.setattr(guard, "select", SimpleNamespace(select=select))
    monkeypatch.setattr(guard, "os", SimpleNamespace(read=read, write=write))

    def supervise():
        return guard.supervise(channel, CID, ROOT, lambda: guard.await_release(channel, 8),
                               stream, stop)

    if error is None:
        assert supervise() == 0
        assert handler is guard.early_release
        stream.assert_called_once()
        stop.assert_not_called()
        assert [row["event"] for row in sent] == [
            "armed", "ready", "pulse", "release", "exec", "exit", "drained"]
        assert sent[3]["pulse_ack"] == sent[2]["challenge"] + "." + "b"*32
    else:
        with pytest.raises(RuntimeError, match=error):
            supervise()
        stream.assert_not_called()
        stop.assert_called_once_with({ROOT})
        expected = ["armed", "ready"]
        if arrival in ("pulse_ack", "queued_at_ack", "wrong_ack", "bare_ack"):
            expected.append("pulse")
        assert [row["event"] for row in sent] == expected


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
            dict(event="ready"), dict(event="pulse"), dict(event="release", root=ROOT),
            dict(event="exec", tid=ROOT)]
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
        case.pipe = pipe
        pipe.wait.return_value = pipe.poll.return_value = case.attach
        pipe.stdout.fileno.return_value = 8
        if case.fault in ("epipe", "pulse_epipe"):
            # The initial hello precedes the event acknowledgements.
            before = 3 if case.fault == "pulse_epipe" else 5
            pipe.stdin.flush.side_effect = [None]*before + [BrokenPipeError("lost ACK pipe")]
        return pipe

    index = 0
    queued = b""

    def frame(row, seq):
        return json.dumps(dict(row, seq=seq, challenge=f"{seq:032x}")).encode() + b"\n"

    def read(fd, size):
        nonlocal index, queued
        assert fd == 8
        if queued:
            data, queued = queued, b""
            return data
        if index < len(rows):
            row = rows[index]
            index += 1
            if case.late and row["event"] == "exec":
                clock[0] = 1.6
            if row["event"] == "pulse" and case.fault in ("same", "split", "partial", "legacy"):
                # Construct the complete release before watch can send the ACK.
                pulse = frame(row, index)
                stale = f"{index:032x}." + "f"*32
                release = rows[index] if case.fault == "legacy" else dict(rows[index], pulse_ack=stale)
                early = frame(release, index + 1)
                index += 1
                cut = {"split": 0, "partial": len(early)//2}.get(case.fault, len(early))
                queued = early[cut:]
                return pulse + early[:cut]
            if row["event"] == "release" and case.fault != "skip":
                ack = case.pipe.stdin.write.call_args_list[3].args[0].split()[1].decode()
                row = dict(row, pulse_ack=ack)
            return frame(row, index)
        if index == len(rows):
            index += 1
            return {"short": b"{", "bad": b"!\n"}.get(case.fault, b"")
        return b""

    def ready(fds, *_):
        silent = index == len(rows) and case.fault == "silent"
        return ([] if silent else fds, [], [])

    def sync(_):
        if case.fault == "disk" and index and rows[index-1]["event"] == "exec":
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


@pytest.mark.parametrize("fault", ["skip", "pulse_epipe", "same", "split", "partial", "legacy", "normal"])
def test_watch_requires_first_pulse(observation, fault, capsys):
    case = observation
    case.code = 0
    case.fault = fault
    case.rows.extend([dict(event="exit", tid=ROOT, code=0), dict(event="drained", failed=False)])
    if fault == "skip":
        del case.rows[2]
        with pytest.raises(RuntimeError, match="missing first pulse"):
            case.watch()
    elif fault == "pulse_epipe":
        with pytest.raises(BrokenPipeError):
            case.watch()
    elif fault != "normal":
        with pytest.raises(RuntimeError, match="unbound release"):
            case.watch()
    else:
        case.watch()
    events = [row["event"] for row in case.log()]
    notices = capsys.readouterr().out.count("awaiting Console release")
    if fault == "normal":
        assert notices == 1
        assert events == ["bind", "armed", "ready", "pulse", "release", "exec",
                          "exit", "drained", "instance_exit"]
        assert case.pipe.stdin.flush.call_count == 8
        writes = case.pipe.stdin.write.call_args_list
        assert case.log()[4]["pulse_ack"] == writes[3].args[0].split()[1].decode()
        assert writes[4].args[0].split()[1] == f"{4:032x}".encode()
        assert "kill" not in case.calls
    else:
        assert notices == int(fault not in ("skip", "pulse_epipe"))
        assert events == (["bind", "armed", "ready"] + ([] if fault == "skip" else ["pulse"])
                          + ["instance_exit", "incomplete_or_failed"])
        expected = 3 if fault == "skip" else 4
        assert case.pipe.stdin.write.call_count == case.pipe.stdin.flush.call_count == expected
        if expected == 4:
            assert case.pipe.stdin.write.call_args.args[0].split()[1].startswith(f"{3:032x}.".encode())
        assert case.calls.count("kill") == 1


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
    pytest.param(False, 0, 0, False, id="clean"),
    pytest.param(False, 0, 0, True, id="only-wait-missing"),
    pytest.param(False, 0, 1, False, id="only-attach-nonzero"),
    (True, 1, 1, False), (True, 0, 0, False),
    (False, 125, 0, False), (True, 1, 0, True),
])
def test_watch_captures_terminal_before_verdict(observation, failed, code, attach, lost_wait):
    case = observation
    case.code, case.attach, case.wait_error = code, attach, lost_wait
    case.rows.extend([dict(event="exit", tid=ROOT, code=int(failed)),
                      dict(event="drained", failed=failed)])
    if failed or code or attach or lost_wait:
        with pytest.raises(RuntimeError, match="failed observation"):
            case.watch()
        assert case.log()[-1]["failed_drain"] is failed
        assert case.log()[-1]["attach_code"] == attach
        assert case.log()[-1]["clean_exit"] is (code == 0 and not lost_wait)
    else:
        case.watch()
    assert case.calls == ["inspect", "attach", "wait", "inspect"]
    assert [r["event"] for r in case.log()[:9]] == [
        "bind", "armed", "ready", "pulse", "release", "exec", "exit", "drained", "instance_exit"]
    end, = [r for r in case.log() if r["event"] == "instance_exit"]
    assert end == dict(event="instance_exit", cid=CID, started="original", finished="done",
                       code=code, wait_code=None if lost_wait else code, oom=False, error=False)
