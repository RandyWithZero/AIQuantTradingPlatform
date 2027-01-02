"""Render the eight CLI verdicts using the pinned ledger's own metrics."""

import json
import subprocess
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "overnight"))
KEYS = [f"{route}/{scenario}/{book}" for route in ("US-S", "HK-S")
        for scenario in ("full", "missing-open") for book in ("strategy", "hold")]


def encoded(record):
    return (json.dumps(record, separators=(",", ":"), allow_nan=False) + "\n").encode()


def checked_output(raw, child):
    source = json.loads(raw)
    lines = child.stdout.splitlines(keepends=True)
    if len(lines) != 9 or child.returncode not in (0, 1):
        raise ValueError("incomplete comparison")
    # Require the actual CLI's plan and exact typed row echoes, including 10.0.
    plan = source["plan"]
    if lines[0] != encoded({"plan": plan}):
        raise ValueError("unexpected comparison plan")
    records = []
    for key, line in zip(KEYS, lines[1:], strict=True):
        result = json.loads(line)["result"]
        expected = dict(key=key, result=result)
        if key in source["groups"]:
            expected["rows"] = source["groups"][key]
        if result["state"] not in ("match", "diff", "missing") or line != encoded(expected):
            raise ValueError(f"unexpected comparison output for {key}")
        records.append(expected)
    if child.returncode != int(any(r["result"]["state"] != "match" for r in records)):
        raise ValueError("CLI exit disagrees with verdicts")
    return plan, records


def render(raw, child, language):
    plan, records = checked_output(raw, child)
    from backend.backtest.overnight import MARKETS, Overnight, money
    from backend.backtest.recovery import _point

    zh = language == "zh"
    markets = {"US-S": "美股" if zh else "US stocks", "HK-S": "港股" if zh else "HK stocks"}
    books = {"strategy": "策略" if zh else "Strategy", "hold": "买入持有" if zh else "Buy and hold"}
    title = "跨日股票回测 · 仅合成数据 · 成本 1×" if zh else "Overnight stocks · Synthetic only · 1× costs"
    net = "期末净收益" if zh else "Net profit"
    drawdown = "最大回撤" if zh else "Max drawdown"
    check = "恢复核对" if zh else "Recovery"
    note = ("两次从头回放与一次收盘恢复，逐一核对九个时点。" if zh else
            "Nine points compared across two fresh replays and one recovery from the closing snapshot.")
    lines = [title, note]
    for record in records:
        route, mode, book = record["key"].split("/")
        if book == "strategy":
            if mode == "full":
                currency = MARKETS[route].currency
                if plan["markets"][route]["currency"] != currency:
                    raise ValueError("market currency mismatch")
                lines.append(f"\n{markets[route]} · {currency}")
                lines.append("  正常开盘" if zh else "  Normal open")
            else:
                lines.append("  缺开盘价" if zh else "  Missing opening quote")
        result = record["result"]
        profit = loss = "NA"
        gap = ""
        if result["state"] == "match":
            # Restore typed points from this capture. Do not run another book.
            points = tuple(_point(row) for row in record["rows"]["first"])
            replay = Overnight(plan["initial_cash_minor"], points)
            profit = money(replay.profit)
            if points[4].equity is None:
                gap = " | 第 5 点权益 NA" if zh else " | Point 5 equity NA"
            rate = replay.drawdown
            if rate is not None:
                loss = f"{rate:.6%}"
            verdict = "一致" if zh else "Match"
        else:
            if result["state"] == "missing":
                verdict = "缺结果" if zh else "Missing result"
            else:
                verdict = "有差异" if zh else "Difference"
            if "point" in result:
                verdict += f' ({result["point"]} / {result["path"]} / {result["field"]})'
        lines.append(f"    {books[book]} | {net} {profit} | {drawdown} {loss}{gap} | {check} {verdict}")
    return "\n".join(lines)


def main(language):
    try:
        raw = subprocess.check_output([sys.executable, "-I", "-B", "-S", HERE / "replay_rows.py"])
        child = subprocess.run(["node", HERE / "compare-cli.mjs"], input=raw,
                               stdout=subprocess.PIPE, check=False)
        text = render(raw, child, language)
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError, IndexError):
        print("回放或比较结果不完整，无法核对。" if language == "zh"
              else "Replay or comparison incomplete. No result.", file=sys.stderr)
        return 2
    print(text)
    return child.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
