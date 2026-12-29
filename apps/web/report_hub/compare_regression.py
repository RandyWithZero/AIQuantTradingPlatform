"""Exercise the real CLI four times against one capture, without a web build."""

import json
import subprocess
import sys
from hashlib import sha256
from pathlib import Path


HERE = Path(__file__).resolve().parent
KEYS = [f"{route}/{scenario}/{book}" for route in ("US-S", "HK-S")
        for scenario in ("full", "missing-open") for book in ("strategy", "hold")]
TARGET = "US-S/full/strategy"
MATCH = {"state": "match"}


def line(value):
    return (json.dumps(value, separators=(",", ":"), allow_nan=False) + "\n").encode()


def log(**record):
    print(json.dumps(record, separators=(",", ":")), flush=True)


def cases(raw):
    yield "original", raw, 0, MATCH

    # Always parse the untouched bytes again. Keep #46's canonical ordering.
    data = json.loads(raw)
    point = data["groups"][TARGET]["second"][1]
    if point["event"] != "U2" or type(point["signal"]) is not int or point["signal"] != 10:
        raise ValueError("expected integer signal 10 at U2")
    point["signal"] = 10.0
    changed = line(data)
    token = b'"signal":10.0,'
    if changed.count(token) != 1 or changed.replace(token, b'"signal":10,') != raw:
        raise ValueError("expected only the U2 numeric token to change")
    yield "signal-type", changed, 1, dict(state="diff", point="U2", path="second", field="signal")

    data = json.loads(raw)
    point = data["groups"][TARGET]["resumed"][4]
    if point["event"] != "U5" or type(point["cash"]) is not int:
        raise ValueError("expected integer cash at U5")
    point["cash"] += 1
    yield "cash-drift", line(data), 1, dict(state="diff", point="U5", path="resumed", field="cash")

    data = json.loads(raw)
    del data["groups"][TARGET]["second"]
    yield "missing-run", line(data), 1, dict(state="missing", point="U1", path="second", field="row")


def main():
    capture = subprocess.run([sys.executable, "-I", "-B", HERE / "replay_rows.py"],
                             stdout=subprocess.PIPE, check=False)
    raw = capture.stdout
    log(replay_exit=capture.returncode, source_sha256=sha256(raw).hexdigest())
    capture.check_returncode()
    original = json.loads(raw)
    groups = original["groups"]
    if line(original) != raw or set(groups) != set(KEYS):
        raise ValueError("expected one capture with eight groups")
    for key in KEYS:
        for path in ("first", "second", "resumed"):
            if not isinstance(groups[key][path], list) or len(groups[key][path]) != 9:
                raise ValueError(f"{key}/{path}: expected nine points")

    verified = []
    for name, payload, code, expected in cases(raw):
        child = subprocess.run(["node", HERE / "compare-cli.mjs"], input=payload,
                               stdout=subprocess.PIPE, check=False)
        log(case=name, cli_exit=child.returncode, expected_exit=code,
            input_sha256=sha256(payload).hexdigest(), stdout_sha256=sha256(child.stdout).hexdigest())
        lines = child.stdout.splitlines(keepends=True)
        if len(lines) != 9 or lines[0] != line({"plan": original["plan"]}):
            raise ValueError(f"{name}: incomplete CLI output or changed plan")
        target = json.loads(lines[1])
        log(case=name, key=target["key"], result=target["result"])
        if child.returncode != code:
            raise ValueError(f"{name}: unexpected CLI exit")
        target_rows = json.loads(payload)["groups"][TARGET]
        for key, actual in zip(KEYS, lines[1:], strict=True):
            # Byte comparison also distinguishes 10.0 from 10 and checks the
            # unchanged seven against the source, not the CLI's own verdict.
            result, rows = (expected, target_rows) if key == TARGET else (MATCH, groups[key])
            if actual != line(dict(key=key, result=result, rows=rows)):
                raise ValueError(f"{name}: unexpected key, verdict or rows at {key}")
        log(case=name, verified_matches=KEYS if code == 0 else KEYS[1:])
        verified.append(name)
    if verified != ["original", "signal-type", "cash-drift", "missing-run"]:
        raise ValueError("incomplete regression sequence")
    log(verified_cases=len(verified))


if __name__ == "__main__":
    main()
