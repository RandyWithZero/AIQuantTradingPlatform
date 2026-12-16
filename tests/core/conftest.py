import json
from pathlib import Path

import pytest

from backend.core.contracts import Acceptance, SCOPE, SOURCE, digest
from backend.core.ledger import Ledger

EXAMPLES = Path(__file__).resolve().parents[2] / "contracts/v1/examples"


@pytest.fixture
def chain():
    return json.loads((EXAMPLES / "chain.json").read_bytes())


@pytest.fixture
def correction():
    return json.loads((EXAMPLES / "correction.json").read_bytes())


@pytest.fixture
def setup_order(chain):
    _, intent, decision, *_ = chain
    risk = decision["payload"]
    accepted = Acceptance(
        scope=SCOPE, source=SOURCE, attempt_id="attempt-1", consumed_by="attempt-1",
        epoch=1, mapped_ref=risk["intent_id"], intent_hash=risk["intent_hash"],
        decision_hash=digest(decision), authorization_id=risk["authorization_id"],
        reservation_id=risk["reservation_id"], reserved_amount=risk["reserved_amount"],
    )
    return dict(intent=json.dumps(intent).encode(), decision=json.dumps(decision).encode(),
                accepted=accepted, cash={"USD": "1000.00", "HKD": "12.34"},
                live_enabled=False, allow_options=False)


@pytest.fixture
def ledger(setup_order):
    return Ledger(**setup_order)
