import csv
import json
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from backend.risk.model import Limits
from tests.risk_markets.conftest import BOOKS, EXAMPLES, POLICY, Scenario, shift

HERE = Path(__file__).parent
STOCKS = ("US-S", "HK-S")
OPTIONS = ("US-C", "US-P", "HK-C", "HK-P")
PLAN = json.loads((HERE / "control-plan.json").read_bytes())


def rows(name, route=None):
    with (HERE / (name + ".tsv")).open(encoding="utf-8") as f:
        return [r for r in csv.DictReader(f, delimiter="\t") if not route or r["route"] == route]


def wire(doc):
    return json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()


def check_bytes(group, filename, raw):
    [entry] = [r for r in rows(group + "-inputs") if r["file"] == filename]
    assert sha256(raw).hexdigest() == entry["sha256"]
    return raw


def merge(obj, patch):
    for key, value in patch.items():
        if value is None:
            del obj[key]
        elif isinstance(value, dict):
            merge(obj[key], value)
        else:
            obj[key] = value


QUOTES = {row["id"]: row for row in rows("quotes")}


def quote(case):
    row = QUOTES[case]
    base = row["base"]
    snap = deepcopy(EXAMPLES[base])
    doc = dict(snapshot=snap, snapshot_id="Q-" + base, received_at=snap["as_of"],
               available_at=snap["as_of"], license="SYNTHETIC_ONLY", delayed=False,
               adjustment_version="raw-v1", **BOOKS[base])
    merge(doc, json.loads(row["patch"]))
    raw = wire(doc)
    assert sha256(raw).hexdigest() == row["sha256"]
    return raw


def risk(route, case=None):
    """Each independent scenario starts from the frozen, external cash plan."""
    case = case or "Q-" + route
    now = QUOTES[case]["at"]
    raw = quote(case)
    s = Scenario(route, at=now)
    expiry = shift(now, 60000)
    assert POLICY == PLAN["policy_hash"]
    assert (PLAN["environment"], PLAN["account_id"]) == ("SIMULATOR", "A")
    assert PLAN["live_enabled"] is PLAN["allow_options"] is False
    s.change(history=(raw,), risk_version=PLAN["risk_version"], clock_skew_ms=PLAN["clock_skew_ms"])
    s.request = replace(s.request, key="R-" + route, intent_id="I-" + route, raw=raw,
                        strategy_run_id=PLAN["strategy_run_id"], strategy_version=PLAN["strategy_version"],
                        expires_at=expiry, quote_hash=sha256(raw).hexdigest())
    if route in STOCKS:
        s.position(cash_cents=PLAN["initial_cash_minor"][s.ctx.portfolio.currency])
        s.mandate(valid_from=shift(now, PLAN["valid_from_ms_relative"]), expires_at=expiry,
                  fee_cents=PLAN["fee_cents"], limits=Limits(**PLAN["limits"]))
    return s


def frozen(route, mode):
    case = route + "-" + mode
    [entry] = [r for r in rows("join") if r["id"] == case]
    raw = (HERE / "join" / (case + ".json")).read_bytes()
    assert sha256(raw).hexdigest() == entry["frozen_plan_sha256"]
    plan = json.loads(raw)
    assert plan["execution_id"] == entry["execution_id"]
    return plan


def report(case, **observed):
    print("QA02", case, json.dumps(observed, sort_keys=True))
