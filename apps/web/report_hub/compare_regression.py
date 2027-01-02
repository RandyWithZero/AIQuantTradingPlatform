"""Exercise the real CLI four times against one capture, without a web build."""

import json
import subprocess
import sys
from decimal import Decimal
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


def check_summary(payload, child, expected):
    """Use the same child output for both languages. Oracles from #40 test_overnight."""
    from summary import render

    # Independent hand-calculation fixtures, never used to produce the report.
    profits = ("7.60", "28.80", "28.00", "69.00")
    rates = (Decimal(20000) / 1008880, Decimal(25000) / 1008900)
    for lang in ("zh", "en"):
        zh = lang == "zh"
        output = render(payload, child, lang)
        sections = output.split("\n\n")
        headers = ("美股 · USD", "港股 · HKD") if zh else ("US stocks · USD", "HK stocks · HKD")
        scenarios = ("正常开盘", "缺开盘价") if zh else ("Normal open", "Missing opening quote")
        if len(sections) != 3 or "1×" not in sections[0]:
            raise ValueError(f"{lang}: incomplete market summary")
        rows = []
        for header, section in zip(headers, sections[1:], strict=True):
            market, full, strategy, held, missing, gap_strategy, gap_held = map(str.strip, section.splitlines())
            if market != header or (full, missing) != scenarios:
                raise ValueError(f"{lang}: unexpected market or scenario at {header}")
            rows.extend((strategy, held, gap_strategy, gap_held))
        for key, row in zip(KEYS, rows, strict=True):
            route, scenario, book = key.split("/")
            market = int(route == "HK-S")
            hold = int(book == "hold")
            label = (("策略", "买入持有") if zh else ("Strategy", "Buy and hold"))[hold]
            gap = scenario == "missing-open"
            profit = profits[market * 2 + hold]
            loss = "NA" if gap else f"{rates[market]:.6%}"
            verdict = "一致" if zh else "Match"
            if key == TARGET and expected != MATCH:
                profit = loss = "NA"
                verdict = ({"missing": "缺结果", "diff": "有差异"} if zh else
                           {"missing": "Missing result", "diff": "Difference"})[expected["state"]]
                verdict += f' ({expected["point"]} / {expected["path"]} / {expected["field"]})'
            if zh:
                detail = f"{label} | 期末净收益 {profit} | 最大回撤 {loss}"
                detail += " | 第 5 点权益 NA" if gap else ""
                detail += f" | 恢复核对 {verdict}"
            else:
                detail = f"{label} | Net profit {profit} | Max drawdown {loss}"
                detail += " | Point 5 equity NA" if gap else ""
                detail += f" | Recovery {verdict}"
            if row != detail:
                raise ValueError(f"{lang}: unexpected summary at {key}")


def main():
    sys.path.insert(0, str(HERE))
    capture = subprocess.run([sys.executable, "-I", "-B", "-S", HERE / "replay_rows.py"],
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
        check_summary(payload, child, expected)
        log(case=name, verified_matches=KEYS if code == 0 else KEYS[1:])
        verified.append(name)
    if verified != ["original", "signal-type", "cash-drift", "missing-run"]:
        raise ValueError("incomplete regression sequence")
    log(verified_cases=len(verified))


if __name__ == "__main__":
    main()
