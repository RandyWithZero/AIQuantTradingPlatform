"""Ops-side foreground custody for one local, already gated instance."""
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
            phase = "release"
        elif phase == "release":
            require(kind == "pulse" or (kind == "release" and msg["root"] == root),
                    "unexpected target start")
            if kind == "release":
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
                phase = "failed" if failed or msg["failed"] else "complete"
            else:
                require(kind in ("pulse", "output"), "unknown event")
        persist(log, msg)
        answer(msg["challenge"])
        if kind == "ready":
            print("Ops observing", cid, "awaiting Console release", flush=True)
    require(phase == "complete", "failed or incomplete observation")


def stop_silent(cid, started):
    # Only the already verified single-use instance. No host PID access.
    current = inspect(cid)
    if (current["State"]["Status"] == "running"
            and current["State"]["StartedAt"] == started
            and current["RestartCount"] == 0):
        subprocess.run(DOCKER + ["container", "kill", "--signal=KILL", cid],
                       check=True, timeout=5, stdout=subprocess.DEVNULL)


def watch(directory, cid, image, console_run, ops_run):
    require(not os.environ.get("DOCKER_HOST") and os.getenv("DOCKER_CONTEXT", "default") == "default",
            "local default context required")
    require(console_run and ops_run and console_run != ops_run, "distinct dispatch records required")
    secret = (directory / "pair").read_bytes()
    require(len(secret) == 32, "invalid pairing")
    item = inspect(cid)
    validate(item, cid, image, hashlib.sha256(secret).hexdigest())
    guard_digest = hashlib.sha256(Path(__file__).with_name("guard.py").read_bytes()).hexdigest()
    with (directory / "events.jsonl").open("x") as log:
        persist(log, dict(event="bind", cid=cid, image=image, time_ns=time.time_ns(),
                          started=item["State"]["StartedAt"], console_run=console_run,
                          ops_run=ops_run, guard=guard_digest, **BINDING))
        pipe = subprocess.Popen(DOCKER + ["attach", "--sig-proxy=false", cid],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            try:
                collect(pipe, log, cid, secret, guard_digest, records(pipe))
            except TimeoutError:
                stop_silent(cid, item["State"]["StartedAt"])
                raise
            require(pipe.wait(timeout=5) == 0, "attach error")
            # Docker can close the attach stream before publishing the exit status.
            status = subprocess.check_output(DOCKER + ["container", "wait", cid], timeout=5)
            require(status.strip() == b"0", "gate failed")
            end = inspect(cid)
            state = end["State"]
            persist(log, dict(event="instance_exit", code=state["ExitCode"],
                              oom=state["OOMKilled"], finished=state["FinishedAt"]))
            require(state["Status"] == "exited" and not state["OOMKilled"]
                    and state["ExitCode"] == 0 and not state["Error"]
                    and state["StartedAt"] == item["State"]["StartedAt"]
                    and end["RestartCount"] == 0, "unclean instance exit")
        except BaseException:
            # End only our attach client. The gate kills its own tree on loss.
            if pipe.poll() is None:
                pipe.kill()
                pipe.wait(timeout=5)
            persist(log, dict(event="incomplete_or_failed", time_ns=time.time_ns()))
            raise
        finally:
            pipe.stdin.close()
            pipe.stdout.close()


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
