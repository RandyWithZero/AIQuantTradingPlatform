"""Read-only buyer trial. Only the selected route comes from HTTP."""

from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from backend.core.markets.samples import decode, encode, example
from backend.options.chain import Context
from backend.options.long_only import INITIAL_MINOR, Trial, long_only_trial


SAMPLES = Path(__file__).resolve().parents[2] / "fixtures/synthetic/options"


def _observations(route, case):
    snapshot = example(route)
    start = datetime.fromisoformat(case["start"])
    if (not case["start"].endswith("Z")
            or start.isoformat(timespec="milliseconds") != case["start"][:-1] + "+00:00"):
        raise ValueError("INVALID_TRIAL_CLOCK")
    books = case["books"]
    if not isinstance(books, list) or len(books) != 4:
        raise ValueError("INVALID_TRIAL_BOOKS")
    for i, book in enumerate(books):
        if not isinstance(book, list) or len(book) != 2:
            raise ValueError("INVALID_TRIAL_QUOTE")
        bid, ask = book
        at = (start + timedelta(seconds=i)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
        yield at, encode(dict(snapshot=dict(snapshot, as_of=at), snapshot_id=route + "/" + at,
                              received_at=at, available_at=at, license="SYNTHETIC_ONLY", delayed=False,
                              bid_minor=bid, ask_minor=ask, adjustment_version="raw-v1"))


def option_trial(route):
    context = Context(**decode((SAMPLES / "market.json").read_bytes())["context"])
    case = decode((SAMPLES / "long-only.json").read_bytes())[route]
    trial = long_only_trial(route, _observations(route, case), context=context)
    if (not isinstance(trial, Trial) or trial.route != route or trial.status != "OPTIONS_DISABLED"
            or trial.currency != case["currency"] or trial.multiplier != case["multiplier"]
            or trial.shares_per_contract != case["shares"]):
        raise ValueError("OPTION_TRIAL_MISMATCH")
    return dict(environment=context.environment, account_id=context.account_id,
                live_enabled=context.live_enabled, allow_options=context.allow_options,
                initial_cash_minor=INITIAL_MINOR, **asdict(trial))
