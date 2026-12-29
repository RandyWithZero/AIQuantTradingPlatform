"""Report the four pinned synthetic histories through the isolated Core trial."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from backend.core.markets.prefix import trial_prefix
from backend.oms import offline
from backend.options.chain import Context
from backend.options.lifecycle.index import read_index


_PLAN = Path(__file__).resolve().parents[2] / "fixtures/synthetic/options/market.json"


def _events(rows, history):
    # Only describe already verified balances. A reversal links by ID, not by
    # equal quantity, a neighbouring row, or the later replacement assignment.
    reversed_by = {r["target"]: r["event_id"] for r in rows if r["kind"] == "REVERSE"}
    cash, shares = history["initial_cash_minor"], history["initial_shares"]
    for row in rows:
        yield {
            **row,
            "cash_before_minor": cash,
            "shares_before": shares,
            "reversed_by": reversed_by.get(row["event_id"]),
        }
        cash, shares = row["cash_minor"], row["shares"]


def _contract(path, route, context):
    source = read_index(route=route, context=context)
    for page in source.pages:
        result = offline.append(path, route, context, page)
        if result not in ("APPENDED", "DUPLICATE"):
            raise ValueError(result)

    trial = trial_prefix(path, route, context)
    if not trial.complete:
        raise ValueError("PAGE_MISSING")
    position = json.loads(source.positions_raw)[route]
    history = json.loads(source.history_raw)
    binding = position["binding"]
    terms = binding["terms"]
    return {
        "market": binding["market"],
        "currency": trial.currency,
        "contract_id": trial.route,
        "side": position["side"],
        "contracts": position["qty"],
        "terms": terms,
        "exercise_style": history["exercise_style"],
        "settlement": history["settlement"],
        "status": source.projection.status,
        "events": list(_events(trial.rows, history)),
    }


def report():
    context = Context(**json.loads(_PLAN.read_bytes())["context"])
    # No caller-supplied files or existing journals. Only the disposable page
    # cursor is writable. Complete all routes and clean up before publication.
    with TemporaryDirectory(prefix="option-replay-", dir="/tmp") as scratch:
        path = Path(scratch) / "pages.db"
        offline.create(path, context)
        contracts = [_contract(path, route, context) for route in offline.ROUTES]
    return {"environment": context.environment, "account_id": context.account_id,
            "live_enabled": context.live_enabled, "allow_options": context.allow_options,
            "contracts": contracts}


def _table(data):
    lines = ["SIMULATOR/A  合成期权只读试算  |  现金单位为各自币种的分，交割单位为股"]
    for contract in data["contracts"]:
        terms = contract["terms"]
        lines.extend([
            "",
            f"{contract['market']}  {contract['currency']}  {contract['contract_id']}  "
            f"{contract['side']} {terms['right']}  {contract['contracts']} 张  "
            f"乘数 {terms['multiplier']}  每张交割 {terms['deliverable']['qty']} 股  "
            f"{contract['status']}",
            "事件号  事件        张数  余张    现金前 → 现金后 (变动)       股数前 → 股数后 (变动)   关联",
        ])
        for row in contract["events"]:
            link = ""
            if row["target"]:
                action = "冲回" if row["kind"] == "REVERSE" else "撤销"
                link = f"{action} {row['target']}"
            elif row["reversed_by"]:
                link = f"由 {row['reversed_by']} 冲回"
            lines.append(
                f"{row['event_id']:<8}{row['kind']:<11}{row['qty']:>4}{row['remaining']:>6}  "
                f"{row['cash_before_minor']:>7} → {row['cash_minor']:>6} ({row['cash_delta_minor']:+7})  "
                f"{row['shares_before']:>5} → {row['shares']:>4} ({row['shares_delta']:+4})   {link}".rstrip()
            )
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--json", action="store_true", help="Include original event times and contract terms")
    args = parser.parse_args(argv)
    try:
        data = report()
    except (ValueError, OSError, sqlite3.Error, RuntimeError) as error:
        print(f"Replay rejected: {error}", file=sys.stderr)
        return 1
    print(json.dumps(data, sort_keys=True) if args.json else _table(data))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
