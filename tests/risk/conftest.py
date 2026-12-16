import json
from dataclasses import asdict, replace
from datetime import datetime
from pathlib import Path

import pytest

from backend.core.contracts import SCOPE, digest
from backend.data.quotes import Quote
from backend.options.chain import Context
from backend.risk.dispatch import Attempt, Fence, Lease
from backend.risk.gate import plan_t1
from backend.risk.model import Inputs, Intake, Keys, Limits, Mandate, Portfolio, Session


ROOT = Path(__file__).resolve().parents[2]


def load(name):
    return json.loads((ROOT / "contracts/v1/examples" / name).read_bytes())


@pytest.fixture
def vectors():
    return load("chain.json")


@pytest.fixture
def qa():
    return json.loads((ROOT / "tests/acceptance/simulator/synthetic-inputs.json").read_bytes())


@pytest.fixture
def raw(vectors):
    return json.dumps(vectors[1]).encode()


@pytest.fixture
def option():
    return load("option-preview.json")


@pytest.fixture
def intake():
    return Intake(SCOPE, (), (), True)


@pytest.fixture
def keys():
    return Keys(*(f"00000000-0000-4000-8000-{n:012}" for n in (3, 14, 15, 16)))


@pytest.fixture
def ctx(vectors):
    now = "2026-01-05T14:30:00.000Z"
    at = datetime.fromisoformat(now)
    boundary = Context("SIMULATOR", "A", True, True, True, "1.0.0", False, False)
    session = Session(boundary, "risk1", "RISK", "T1")
    limits = Limits(10, 10000, 12, 12000, 2000, 2, 2000, 5000, 3)
    mandate = Mandate(SCOPE, "00000000-0000-4000-8000-000000000012", "demo-v1",
                      "US-fixture-v1", "SYNTH", "STOCK", "BUY", "LIMIT", "DAY", "USD",
                      1, 0, now, "2026-01-05T14:31:00.000Z", 7, digest(load("policy.json")), limits)
    book = Portfolio(SCOPE, "portfolio-1", now, "USD", 100000, 0, 0, (), 0, 0, 0, True)
    quote = Quote("SYNTH", "book-1", at, at, at, "US-fixture-v1", "raw-v1",
                  "SYNTHETIC_ONLY", False, 999, 1000)
    return Inputs(session, mandate, json.dumps(vectors[0]).encode(), json.dumps(load("quote.json")).encode(),
                  book, quote, now, clock_skew_ms=0, kill_switch=False, frozen=False, connected=True,
                  healthy=True, reconciled=True, entitled=True, strategy_enabled=True,
                  revoked=False, risk_version=7)


@pytest.fixture
def as_preview():
    def convert(ctx):
        return replace(ctx, session=replace(ctx.session, operation="PREVIEW"))
    return convert


@pytest.fixture
def dispatch(ctx, raw, intake, keys):
    plan = plan_t1(raw, ctx, intake, keys)
    lease = Lease("worker1", 1, "2026-01-05T14:30:30.000Z")
    i = "00000000-0000-4000-8000-000000000013"
    attempt = Attempt("00000000-0000-4000-8000-000000000021", plan.binding_hash, lease, ctx.now)

    def inputs(stage):
        ready = stage == "T2"
        state = "READY" if ready else "ATTEMPTED"
        fence = Fence(SCOPE, "RISK", plan.binding_hash, (i, i, keys.authorization_id, keys.reservation_id),
                      lease, True, True, True, state, None if ready else attempt,
                      None if ready else digest(asdict(attempt)), None if ready else attempt.attempt_id, ready)
        actor, role = ("sim1", "LOCAL_SIM") if stage == "H3" else ("worker1", "EXECUTOR")
        session = Session(ctx.session.boundary, actor, role, stage)
        p = replace(ctx.portfolio, reserved_cents=10000, outstanding=(replace(plan.reservation, state=state),))
        return stage, raw, replace(ctx, session=session, portfolio=p), plan, fence, lease if ready else attempt
    return inputs
