import json
from datetime import datetime
from pathlib import Path

import pytest

from backend.data.outbox import digest
from backend.data.quotes import Quote

EXAMPLES = Path(__file__).resolve().parents[2] / "contracts/v1/examples"


@pytest.fixture
def binding():
    _, intent, decision, *_ = json.loads((EXAMPLES / "chain.json").read_text())
    risk = decision["payload"]
    issuance = dict(environment="SIMULATOR", account_id="A", decision_event_id=decision["event_id"],
                    decision_hash=digest(decision), authorization_id=risk["authorization_id"],
                    reservation_id=risk["reservation_id"], valid_from=risk["evaluated_at"],
                    expires_at=risk["expires_at"], risk_version=1)
    return intent, decision, issuance, risk["evaluated_at"]


@pytest.fixture
def denial():
    return json.loads((EXAMPLES / "denied.json").read_text())


@pytest.fixture
def tick():
    t = datetime.fromisoformat("2026-01-05T14:30:00.000Z")
    return Quote("SYNTH", "q1", t, t, t, "US-fixture-v1", "raw-v1",
                 "SYNTHETIC_ONLY", False, 999, 1001)
