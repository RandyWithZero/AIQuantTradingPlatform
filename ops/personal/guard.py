"""Private Linux/amd64 PID 1. No arbitrary target, Docker socket or host PID access."""
import base64
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import signal
import struct
import subprocess
import time

REVISION = "d79dcdad987a3dbf14c2ae6deff80efe5944dc60"
WEB_TREE = "aeb41f859d82b440ac27901e7506367b53031320"
CWD = "/src/apps/web"
COMMAND = ["node", "--test", "personal/state.test.mjs"]
EXECUTOR = "b1bf84f0-7a81-4276-9b29-deb1ac4e9d2c"
OBSERVER = "8efbfe84-eef3-429c-ba7d-d7533cf30295"
UNTIL = 1798776000  # 2027-01-01 04:00 UTC
SCOPE = dict(MODE="SIMULATOR", ACCOUNT_ID="A", LIVE_ENABLED="false", ALLOW_OPTIONS="false")
BINDING = dict(revision=REVISION, tree=WEB_TREE, cwd=CWD, argv=COMMAND,
               executor=EXECUTOR, observer=OBSERVER, until=UNTIL)
HEARTBEAT = 0.25
ACK_LIMIT = 1.0
libc = c.CDLL(None, use_errno=True)


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def web_tree(directory):
    """Reproduce the Git tree of the sealed web export (only 100644 files)."""
    entries = []
    for path in directory.iterdir():
        require(not path.is_symlink(), "source link")
        if path.is_dir():
            mode, key, oid = b"40000", path.name + "/", web_tree(path)
        else:
            require(path.is_file() and not path.stat().st_mode & 0o111, "source mode")
            mode, key, oid = b"100644", path.name, git_id(b"blob", path.read_bytes())
        entries.append((key, mode + b" " + path.name.encode() + b"\0" + oid))
    return git_id(b"tree", b"".join(entry for _, entry in sorted(entries)))


def git_id(kind, body):
    return hashlib.sha1(kind + b" " + str(len(body)).encode() + b"\0" + body).digest()


def remaining():
    seconds = UNTIL - time.time()
    require(seconds > 0, "expired")
    return seconds


def hello(channel):
    cid = channel.receive(time.monotonic() + min(90, remaining()))
    require(len(cid) == 64 and cid == bytes.fromhex(cid).hex()
            and os.uname().nodename == cid[:12], "wrong instance")
    return cid


def timely(end):
    remaining()
    require(time.monotonic() < end, "observer timeout")


class Channel:
    """The observer returns the private pairing value and each fresh challenge
    only after persisting the event. stdin/stdout never reach the test process.
    """
    def __init__(self, pairing):
        self.pairing = pairing
        self.sequence = 0
        self.next_beat = 0
        self.deadline = None
        self.pulse_ack = None

    def receive(self, end):
        data = bytearray()
        while not data.endswith(b"\n"):
            left = end - time.monotonic()
            require(left > 0 and select.select([0], [], [], left)[0], "observer timeout")
            timely(end)
            chunk = os.read(0, 512)
            require(chunk and len(data) + len(chunk) <= 512, "observer lost")
            data.extend(chunk)
        token, answer = data.decode("ascii").strip().split()
        require(len(token) == 64 and hashlib.sha256(bytes.fromhex(token)).hexdigest() == self.pairing,
                "wrong observer")
        timely(end)
        return answer

    def record(self, kind, **fields):
        if self.deadline is not None:
            timely(self.deadline)
        end = time.monotonic() + min(ACK_LIMIT, remaining())
        self.sequence += 1
        challenge = secrets.token_hex(16)
        if kind == "release":
            require(self.pulse_ack is not None, "missing first pulse ACK")
            fields["pulse_ack"] = self.pulse_ack
        event = dict(seq=self.sequence, event=kind, time_ns=time.time_ns(),
                     challenge=challenge, **fields)
        wire = (json.dumps(event, separators=(",", ":")) + "\n").encode()
        require(os.write(1, wire) == len(wire), "short event")
        reply = self.receive(end)
        if kind == "pulse" and self.pulse_ack is None:
            echoed, _, nonce = reply.partition(".")
            require(echoed == challenge, "out of sequence")
            require(re.fullmatch("[0-9a-f]{32}", nonce), "invalid first pulse ACK")
            self.pulse_ack = reply
        else:
            require(reply == challenge, "out of sequence")
        timely(end)
        self.deadline = end
        now = time.monotonic()
        self.next_beat = now + min(HEARTBEAT, (end - now) / 2)
        return end

    def check(self):
        remaining()
        if self.deadline is not None:
            timely(self.deadline)
        require(not select.select([0], [], [], 0)[0], "observer disconnected or unsolicited input")
        if time.monotonic() >= self.next_beat:
            return self.record("pulse")
        return None

    def resume(self, tid, deliver=0):
        timely(self.deadline)
        trace(SYSCALL, tid, 0, deliver)


# ptrace is restricted to our own stopped child and its kernel-reported descendants.
TRACEME, SYSCALL = 0, 24
SETOPTIONS, GETEVENTMSG, GETINFO = 0x4200, 0x4201, 0x420e
OPTIONS = 1 | 2 | 4 | 8 | 16 | (1 << 20)  # TRACESYSGOOD, FORK/VFORK/CLONE, EXEC, EXITKILL
WALL = 0x40000000
NETWORK = {41: "socket", 42: "connect", 43: "accept", 44: "sendto", 46: "sendmsg",
           49: "bind", 50: "listen", 288: "accept4", 307: "sendmmsg"}
# Do not allow unobservable asynchronous I/O or a tracee to change the monitor.
UNSUPPORTED = {101, 425, 426, 427, 438}  # ptrace, io_uring, pidfd_getfd


def trace(request, pid, address=0, data=0):
    if libc.ptrace(request, pid, address, data) == -1:
        raise OSError(c.get_errno(), "ptrace")


def restrict_clone():
    # Only in the no-new-privileges child. Force libc's legacy clone fallback
    # so flags are scalar syscall arguments, never a mutable clone3 pointer.
    class Instruction(c.Structure):
        _fields_ = [("op", c.c_ushort), ("yes", c.c_ubyte), ("no", c.c_ubyte), ("k", c.c_uint)]

    class Program(c.Structure):
        _fields_ = [("len", c.c_ushort), ("filter", c.POINTER(Instruction))]

    rules = (Instruction * 4)(Instruction(0x20, 0, 0, 0), Instruction(0x15, 0, 1, 435),
                              Instruction(6, 0, 0, 0x50000 | 38), Instruction(6, 0, 0, 0x7fff0000))
    require(libc.prctl(22, 2, c.byref(Program(len(rules), rules)), 0, 0) == 0, "clone filter")


def syscall_event(tid):
    info = c.create_string_buffer(128)
    size = libc.ptrace(GETINFO, tid, len(info), c.byref(info))
    require(size >= 24, "no syscall info")
    op, arch = struct.unpack_from("=B3xI", info)
    require(arch == 0xc000003e and op in (1, 2), "unsupported ABI")
    if op == 2:
        return None
    require(size >= 80, "short syscall")
    nr, arg = struct.unpack_from("=QQ", info, 24)
    if nr in NETWORK or (nr == 53 and arg != 1):  # AF_UNIX socketpair is local IPC
        return ("network", dict(tid=tid, call=NETWORK.get(nr, "socketpair")))
    if nr in UNSUPPORTED or nr >= 0x40000000 or (nr == 56 and arg & 0x00800000):
        return ("unsupported", dict(tid=tid, syscall=nr))
    return None


def child(output):
    try:
        os.dup2(os.open(os.devnull, os.O_RDONLY), 0)
        os.dup2(output, 1)
        os.dup2(output, 2)
        os.closerange(3, os.sysconf("SC_OPEN_MAX"))
        restrict_clone()
        trace(TRACEME, 0)
        os.kill(os.getpid(), signal.SIGSTOP)
        os.execvpe("node", COMMAND, dict(SCOPE, PATH="/usr/local/bin:/usr/bin:/bin", TZ="UTC"))
    except BaseException:
        os._exit(125)


def events(channel, output, wake, live, stopping):
    # A newborn's initial stop can be delivered before its parent's event.
    early = set()
    newborn = set()
    while True:
        channel.check()
        if select.select([output], [], [], 0)[0] and (chunk := os.read(output, 2048)):
            yield "output", dict(data=base64.b64encode(chunk).decode())
        try:
            tid, status = os.waitpid(-1, WALL | os.WNOHANG)
        except ChildProcessError:
            require(not early and not newborn, "incomplete fork")
            while chunk := os.read(output, 2048):
                yield "output", dict(data=base64.b64encode(chunk).decode())
            return
        if not tid:
            timeout = max(0, channel.next_beat - time.monotonic())
            ready = select.select([wake, output, 0], [], [], timeout)[0]
            if wake in ready:
                os.read(wake, 65536)
            continue
        if os.WIFEXITED(status) or os.WIFSIGNALED(status):
            newborn.discard(tid)
            yield "exit", dict(tid=tid, code=os.waitstatus_to_exitcode(status))
            continue
        require(os.WIFSTOPPED(status), "unexpected wait")
        event, sig = status >> 16, os.WSTOPSIG(status)
        deliver = 0
        if event in (1, 2, 3):
            new = c.c_ulong()
            trace(GETEVENTMSG, tid, 0, c.byref(new))
            yield "birth", dict(tid=new.value, parent=tid)
            if new.value in early:
                early.remove(new.value)
                if not stopping():
                    channel.resume(new.value)
            else:
                newborn.add(new.value)
        elif event == 4:
            yield "exec", dict(tid=tid)
        elif sig == (signal.SIGTRAP | 0x80):
            if hit := syscall_event(tid):
                yield hit
        elif sig == signal.SIGSTOP:
            if tid not in newborn:
                require(tid not in live and tid not in early, "unexpected stop")
                early.add(tid)
                continue
            newborn.remove(tid)
        else:
            deliver = sig
        if not stopping():
            channel.resume(tid, deliver)


def kill_tasks(live):
    # Only IDs learned from our own fork and kernel fork events.
    for tid in live:
        try:
            os.kill(tid, signal.SIGKILL)
        except ProcessLookupError:
            pass


def supervise(channel, cid, root, release, stream, terminate):
    live = {root}
    failed = executed = False
    tail = b""
    try:
        channel.record("armed", cid=cid, root=root, **BINDING,
                       guard=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        release()
        deadline = channel.record("release", root=root)
        for kind, fields in stream(live, lambda: failed, deadline):
            tid = fields.get("tid")
            fault = kind in ("network", "unsupported")
            if kind == "birth":
                require(fields["parent"] in live and tid not in live, "unknown fork")
                live.add(tid)
            elif kind == "exit":
                live.remove(tid)
                fault = fields["code"] != 0
            elif kind == "exec":
                require(tid in live, "unknown exec")
                executed |= tid == root
            elif kind == "output":
                block = tail + base64.b64decode(fields["data"], validate=True)
                fault = b"not ok " in block or b"# SKIP" in block or b"# TODO" in block
                tail = block[-16:]
            else:
                require(fault and tid in live, "unexpected trace event")
            failed |= fault
            if failed:
                terminate(live)
            channel.record(kind, **fields)
        require(not live and executed, "incomplete tree")
        channel.record("drained", failed=failed)
        return 1 if failed else 0
    except BaseException:
        terminate(live)
        raise


def early_release(*_):
    raise RuntimeError("premature release")


def await_release(channel, wake):
    signal.signal(signal.SIGUSR1, early_release)
    channel.record("ready")
    # Keep the rejecting handler through the first scheduled pulse and its
    # authenticated ACK. Never carry a pending wakeup across this boundary.
    while (deadline := channel.check()) is None:
        timeout = max(0, channel.next_beat - time.monotonic())
        require(not select.select([wake, 0], [], [], timeout)[0], "premature release or input")
    require(not select.select([wake], [], [], 0)[0], "premature release")
    timely(deadline)
    signal.signal(signal.SIGUSR1, lambda *_: None)
    while True:
        channel.check()
        timeout = max(0, channel.next_beat - time.monotonic())
        if wake in select.select([wake, 0], [], [], timeout)[0]:
            require(os.read(wake, 4096) == bytes([signal.SIGUSR1]), "unexpected release")
            signal.signal(signal.SIGUSR1, early_release)
            return


def start_target(channel, pid, deadline):
    channel.check()
    # A later pulse cannot extend the original release challenge.
    signal.setitimer(signal.ITIMER_REAL, remaining())
    timely(deadline)
    trace(SYSCALL, pid)


def guard():
    require(os.getpid() == 1 and os.getuid() != 0 and os.uname().machine == "x86_64",
            "private non-root Linux amd64 init required")
    signal.signal(signal.SIGUSR1, early_release)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP, signal.SIGALRM):
        signal.signal(sig, lambda *_: os._exit(125))
    signal.setitimer(signal.ITIMER_REAL, min(120, remaining()))
    require(libc.prctl(4, 0, 0, 0, 0) == 0, "private observer descriptors")
    require(os.getcwd() == CWD and all(os.getenv(k) == v for k, v in SCOPE.items()), "scope")
    subprocess.run(["/bin/sh", "-eu", "/src/ops/simulator/isolation.sh"],
                   stdout=subprocess.DEVNULL, check=True)
    require(web_tree(Path(CWD)).hex() == WEB_TREE, "wrong web export")
    channel = Channel(os.environ["PAIR_SHA256"])
    os.set_blocking(1, False)
    cid = hello(channel)
    output, writer = os.pipe()
    pid = os.fork()
    if not pid:
        child(writer)
    os.close(writer)
    _, status = os.waitpid(pid, 0)
    require(os.WIFSTOPPED(status) and os.WSTOPSIG(status) == signal.SIGSTOP, "no initial stop")
    trace(SETOPTIONS, pid, 0, OPTIONS)
    wake, notify = os.pipe2(os.O_NONBLOCK | os.O_CLOEXEC)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(notify)

    def stream(live, stopping, deadline):
        start_target(channel, pid, deadline)
        yield from events(channel, output, wake, live, stopping)

    return supervise(channel, cid, pid, lambda: await_release(channel, wake), stream, kill_tasks)


if __name__ == "__main__":
    try:
        result = guard()
    except BaseException:
        # EXITKILL and private namespace init exit are the final loss interlock.
        os._exit(125)
    os._exit(result)
