"""Trusted inputs for independent, cash-only synthetic accounts."""
import json
from dataclasses import replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest

from backend.options.chain import Context
from backend.risk.markets.checks import Evidence, Request
from backend.risk.markets.gate import MarketGate
from backend.risk.model import Limits, Mandate, Portfolio, Session


ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())
BOOKS = json.loads((ROOT / "tests/data/market_quotes.json").read_bytes())["books"]
POLICY = sha256(b"fixed-synthetic-cash-only").hexdigest()
BOUNDARY = Context("SIMULATOR", "A", True, True, True, "2.0.0", False, False)
SCOPE = ("SIMULATOR", "A")


def wire(obj):
    return json.dumps(obj, sort_keys=True).encode()


def shift(at, ms):
    moment = datetime.fromisoformat(at) + timedelta(milliseconds=ms)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Scenario:
    def __init__(self, route, sample=None, at=None):
        self.route = route
        sample = sample or EXAMPLES[route]
        source = sample["as_of"]
        now = at or source
        raw = wire(dict(snapshot=sample, snapshot_id=route + "-1", received_at=source,
                        available_at=source, license="SYNTHETIC_ONLY", delayed=False,
                        adjustment_version="raw-v1", **BOOKS[route]))
        self.request = Request("K1", "I1", "run", "v2", shift(now, 10000),
                               sha256(raw).hexdigest(), raw)
        portfolio = mandate = None
        if route in ("US-S", "HK-S"):
            market, instrument, currency, tick = {
                "US-S": ("US", "SYNTH", "USD", 1),
                "HK-S": ("HK", "HK_SYNTH", "HKD", 5),
            }[route]
            portfolio = Portfolio(SCOPE, "P", now, currency, 2000000, 0, 0, (), 0, 0, 0, True)
            limits = Limits(500, 1200000, 600, 1300000, 7500, 10, 5000, 10000, 5)
            mandate = Mandate(SCOPE, "run", "v2", market, instrument, "STOCK", "BUY",
                              "LIMIT", "DAY", currency, tick, 0, shift(now, -10), shift(now, 10000),
                              1, POLICY, limits)
        self.ctx = Evidence(session=Session(BOUNDARY, "sim", "RISK", "ENTRY"), now=now,
                            clock_skew_ms=0, history=(raw,), mandate=mandate, portfolio=portfolio,
                            risk_version=1, policy_hash=POLICY, strategy_enabled=True, entitled=True,
                            connected=True, healthy=True, reconciled=True, frozen=False,
                            revoked=False, kill_switch=False)
        self.gate = MarketGate(self.read)

    def read(self, stage, route):
        role = "EXECUTOR" if stage == "CALL" else "RISK"
        return replace(self.ctx, session=replace(self.ctx.session, role=role, operation=stage))

    def change(self, **changes):
        self.ctx = replace(self.ctx, **changes)

    def position(self, **changes):
        self.change(portfolio=replace(self.ctx.portfolio, **changes))

    def mandate(self, **changes):
        self.change(mandate=replace(self.ctx.mandate, **changes))

    def query(self, **changes):
        doc = json.loads(self.request.raw)
        doc["snapshot"].update(changes)
        return replace(self.request, raw=wire(doc))


@pytest.fixture
def scenario():
    return Scenario


@pytest.fixture(params=["US-S", "HK-S"])
def stock(request):
    return Scenario(request.param)


@pytest.fixture(params=["US-C", "US-P", "HK-C", "HK-P"])
def option(request):
    return Scenario(request.param)
