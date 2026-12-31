"""Ops-side foreground custody for one local, already gated instance."""
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import sys
import time

if __package__:
    from .guard import BINDING, CWD, SCOPE, remaining, require
else:
    from guard import BINDING, CWD, SCOPE, remaining, require

DOCKER = ["docker", "--context", "default"]
ENTRY = ["/usr/bin/python3", "-I", "-S", "-B", "/guard.py"]


def inspect(cid):
    require(re.fullmatch("[0-9a-f]{64}", cid), "full container ID required")
    item, = json.loads(subprocess.check_output(
        DOCKER + ["container", "inspect", cid], timeout=5))
    require(item["Id"] == cid, "instance mismatch")
    return item


def validate(item, cid, image, digest):
    host, config = item["HostConfig"], item["Config"]
    require(item["Id"] == cid and item["State"]["Status"] == "running"
            and item["RestartCount"] == 0 and not host["AutoRemove"]
            and host["RestartPolicy"]["Name"] in ("", "no"), "wrong lifecycle")
    require(item["Image"] == image and re.fullmatch("sha256:[0-9a-f]{64}", image)
            and [item["Path"], *item["Args"]] == ENTRY and config["WorkingDir"] == CWD
            and config["Hostname"] == cid[:12] and config["OpenStdin"] and not config["Tty"]
            and not host.get("Init") and not config.get("Healthcheck"), "wrong target")
    require(host["NetworkMode"] == "none" and not host["PortBindings"]
            and host["PidMode"] in ("", "private") and host["ReadonlyRootfs"]
            and not host["Privileged"] and not host["CapAdd"] and not host["Devices"]
            and "ALL" in (host["CapDrop"] or [])
            and host["SecurityOpt"] in (["no-new-privileges"], ["no-new-privileges:true"]),
            "wrong isolation")
    mounts = item["Mounts"]
    require(len(mounts) == 2 and {m["Destination"] for m in mounts} == {"/src", "/guard.py"}
            and all(not m["RW"] and m["Type"] == "bind" for m in mounts), "wrong inputs")
    env = dict(line.split("=", 1) for line in config["Env"])
    require(all(env.get(k) == v for k, v in dict(SCOPE, PAIR_SHA256=digest).items()),
            "scope or pairing mismatch")


def persist(log, event):
    log.write(json.dumps(event, separators=(",", ":")) + "\n")
    log.flush()
    os.fsync(log.fileno())


def records(pipe):
    # Bound a silent/stalled tracer independently of its own timer. A partial
    # frame does not renew the deadline. Only the attach client's stdout is read.
    expires = time.monotonic() + 5
    pending = b""
    while True:
        left = expires - time.monotonic()
        if left <= 0 or not select.select([pipe.stdout], [], [], left)[0]:
            raise TimeoutError("silent gate")
        block = os.read(pipe.stdout.fileno(), 8192)
        if time.monotonic() >= expires:
            raise TimeoutError("late gate frame")
        if not block:
            require(not pending, "short final event")
            return
        pending += block
        while b"\n" in pending:
            row, pending = pending.split(b"\n", 1)
            yield row
            expires = time.monotonic() + 1.5
        require(len(pending) <= 8192, "oversized frame")


def collect(pipe, log, cid, secret, guard_digest, rows):
    def answer(value):
        pipe.stdin.write(secret.hex().encode() + b" " + value.encode("ascii") + b"\n")
        pipe.stdin.flush()

    answer(cid)
    phase = "armed"
    pulse_ack = None
    root = None
    live = set()
    failed = executed = False
    for number, raw in enumerate(rows, 1):
        remaining()
        msg = json.loads(raw)
        kind = msg["event"]
        require(msg["seq"] == number and re.fullmatch("[0-9a-f]{32}", msg["challenge"]),
                "broken event sequence")
        if phase == "armed":
            root = msg["root"]
            expected = dict(BINDING, cid=cid, guard=guard_digest)
            require(kind == "armed" and type(root) is int and root > 1
                    and all(msg.get(k) == v for k, v in expected.items()), "wrong binding")
            live.add(root)
            phase = "ready"
        elif phase == "ready":
            require(kind == "ready", "missing takeover")
            phase = "first_pulse"
        elif phase == "first_pulse":
            require(kind == "pulse", "missing first pulse")
        elif phase == "release":
            require(kind == "pulse" or (kind == "release" and msg["root"] == root),
                    "unexpected target start")
            if kind == "release":
                require(pulse_ack is not None and msg.get("pulse_ack") == pulse_ack,
                        "unbound release")
                phase = "tracking"
        else:
            require(phase == "tracking", "unexpected event after drain")
            if kind == "birth":
                require(msg["parent"] in live and msg["tid"] not in live, "unbound child")
                live.add(msg["tid"])
            elif kind == "exit":
                live.remove(msg["tid"])
                failed |= msg["code"] != 0
            elif kind == "exec":
                require(msg["tid"] in live, "unbound exec")
                executed |= msg["tid"] == root
            elif kind in ("network", "unsupported"):
                failed = True
            elif kind == "drained":
                require(not live and executed, "incomplete tree")
                require(type(msg["failed"]) is bool, "invalid drain")
                phase = "failed" if failed or msg["failed"] else "complete"
            else:
                require(kind in ("pulse", "output"), "unknown event")
        persist(log, msg)
        if phase == "first_pulse" and kind == "pulse":
            # Only this observer can supply the fresh suffix after persistence.
            pulse_ack = msg["challenge"] + "." + secrets.token_hex(16)
            answer(pulse_ack)
            phase = "release"
            print("Ops observing", cid, "first pulse acknowledged, awaiting Console release", flush=True)
        else:
            answer(msg["challenge"])
    require(phase in ("complete", "failed"), "incomplete observation")
    return phase == "failed"


def bound_state(cid, started):
    current = inspect(cid)
    require(current["Id"] == cid and current["State"]["StartedAt"] == started
            and current["RestartCount"] == 0, "instance changed")
    return current["State"]


def stop_bound(cid, started):
    if bound_state(cid, started)["Status"] == "running":
        subprocess.run(DOCKER + ["container", "kill", "--signal=KILL", cid],
                       check=True, timeout=5, stdout=subprocess.DEVNULL)
        return "kill_sent"
    return "not_running"


def record_exit(log, cid, started):
    # Attach EOF can precede exit publication. Keep inspect evidence even
    # when wait is unavailable or returns a nonzero container exit code.
    waited = None
    with suppress(subprocess.SubprocessError, OSError, ValueError):
        waited = int(subprocess.check_output(DOCKER + ["container", "wait", cid], timeout=5))
    state = bound_state(cid, started)
    require(state["Status"] == "exited" and state["FinishedAt"]
            and type(state["ExitCode"]) is int, "no terminal state")
    persist(log, dict(event="instance_exit", cid=cid, started=started,
                      finished=state["FinishedAt"], code=state["ExitCode"],
                      wait_code=waited, oom=state["OOMKilled"], error=bool(state["Error"])))
    return waited == state["ExitCode"] == 0 and not state["OOMKilled"] and not state["Error"]


def watch(directory, cid, image, console_run, ops_run):
    require(not os.environ.get("DOCKER_HOST") and os.getenv("DOCKER_CONTEXT", "default") == "default",
            "local default context required")
    require(console_run and ops_run and console_run != ops_run, "distinct dispatch records required")
    secret = (directory / "pair").read_bytes()
    require(len(secret) == 32, "invalid pairing")
    item = inspect(cid)
    validate(item, cid, image, hashlib.sha256(secret).hexdigest())
    guard_digest = hashlib.sha256(Path(__file__).with_name("guard.py").read_bytes()).hexdigest()
    started = item["State"]["StartedAt"]
    require(started, "missing instance start")
    with (directory / "events.jsonl").open("x") as log:
        pipe = None
        try:
            persist(log, dict(event="bind", cid=cid, image=image, time_ns=time.time_ns(),
                              started=started, console_run=console_run, ops_run=ops_run,
                              guard=guard_digest, **BINDING))
            pipe = subprocess.Popen(DOCKER + ["attach", "--sig-proxy=false", cid],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            failed = collect(pipe, log, cid, secret, guard_digest, records(pipe))
            attach = pipe.wait(timeout=5)
            clean = record_exit(log, cid, started)
        except BaseException as fault:
            # Every failed custody path, including EOF, EPIPE, storage failure
            # and malformed events, enters the same instance-bound stop.
            stop = terminal = "UNKNOWN"
            try:
                stop = stop_bound(cid, started)
            except Exception as error:
                stop = type(error).__name__
            with suppress(Exception):
                record_exit(log, cid, started)
                terminal = "recorded"
            with suppress(Exception):
                persist(log, dict(event="incomplete_or_failed", time_ns=time.time_ns(),
                                  cause=type(fault).__name__, stop=stop, terminal=terminal,
                                  network="UNKNOWN", last_child="UNKNOWN"))
            raise
        finally:
            if pipe is not None:
                with suppress(Exception):
                    if pipe.poll() is None:
                        pipe.kill()
                        pipe.wait(timeout=5)
                for handle in (pipe.stdin, pipe.stdout):
                    with suppress(OSError):
                        handle.close()
        if failed or attach != 0 or not clean:
            persist(log, dict(event="failed", time_ns=time.time_ns(), failed_drain=failed,
                              attach_code=attach, clean_exit=clean))
            raise RuntimeError("failed observation")


if __name__ == "__main__":
    os.umask(0o077)
    remaining()
    mode, path, *args = sys.argv[1:]
    directory = Path(path)
    if mode == "pair" and not args:
        directory.mkdir(mode=0o700)
        value = secrets.token_bytes(32)
        with (directory / "pair").open("xb") as out:
            out.write(value)
        print(hashlib.sha256(value).hexdigest())
    elif mode == "watch" and len(args) == 4:
        watch(directory, *args)
    else:
        raise SystemExit("pair NEW_DIR | watch DIR CID IMAGE_ID CONSOLE_RUN OPS_RUN")
