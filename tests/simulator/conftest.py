"""Standalone trusted observations for the reviewed synthetic case."""

import json
from dataclasses import asdict
from pathlib import Path

import pytest

from backend.core.contracts import digest
from backend.simulator.evidence import Attempt, Config, DOMAIN, Grant, Local, Origin, Review
from backend.simulator.gateway import Gateway


ROOT = Path(__file__).resolve().parents[2]
VECTORS = ROOT / "contracts/v1/examples"


@pytest.fixture
def qa():
    return json.loads((ROOT / "tests/acceptance/simulator/synthetic-inputs.json").read_bytes())


@pytest.fixture
def inputs(qa):
    signal, intent, decision, *_ = json.loads((VECTORS / "chain.json").read_bytes())
    assert qa["quote"]["price"] == intent["payload"]["limit_price"]
    assert qa["intent"]["quantity"] == intent["payload"]["qty"]
    assert digest(json.loads((VECTORS / "quote.json").read_bytes())) == signal["payload"]["source_data_hash"]
    policy = digest(json.loads((VECTORS / "policy.json").read_bytes()))
    grant = Grant("synthetic-risk", decision["event_id"], digest(decision),
                  "00000000-0000-4000-8000-000000000015", 0, 60000, 1)
    reservation = "00000000-0000-4000-8000-000000000016"
    t = Attempt(DOMAIN, "00000000-0000-4000-8000-000000000013", "demo-buy-001",
                "106779895d94105f7429e4e3cc51ce9cc9d96e13a7a1f06a7fbddeaa6aa43b63",
                "00000000-0000-4000-8000-000000000014", reservation,
                grant, "attempt1", "worker1", 1, 90000)
    fingerprint = digest(asdict(t))
    origin = Origin(*(json.dumps(e).encode() for e in (signal, intent, decision)),
                    t, digest(asdict(grant)), fingerprint, "journal-1")
    local = Local("journal-1", (t,), "attempt1", grant, reservation, "100.00",
                  (), (t.ref,), (), (), True)
    review = Review(now=0, owner="worker1", epoch=1, lease_end=90000, risk_version=1,
                    policy_hash=policy, reviewed_attempt=fingerprint, quote_at=-1000, positions_at=0,
                    clock_skew=0, connected=True, healthy=True, entitled=True, delayed=False,
                    revoked=False, stopped=False, frozen=False, unknown_since=None, limits_ok=True)
    config = Config(**qa["configuration"], instrument_id="SYNTH", venue="LOCAL_SIM",
                    currency="USD", tick_cents=1)
    sessions = {"worker1": (DOMAIN, frozenset({"submit"})),
                "oms": (DOMAIN, frozenset({"read", "cancel"})),
                "recover": (DOMAIN, frozenset({"seal"})),
                "venue": (DOMAIN, frozenset({"control"})),
                "other": (("SIMULATOR", "B", "LOCAL_SIM", "sim1"),
                          frozenset({"read", "submit", "seal", "cancel", "control"}))}
    sessions["worker2"] = sessions["worker1"]
    access = {name: (*entry, name) for name, entry in sessions.items()}
    return dict(config=config, origin=origin, local=local, review=review, resolve=access.get)


@pytest.fixture
def ticket(inputs):
    return inputs["origin"].attempt


@pytest.fixture
def gateway(inputs):
    return Gateway(**inputs)


@pytest.fixture
def opened(gateway, ticket):
    gateway.submit("worker1", ticket)
    return gateway


@pytest.fixture
def fill(qa, ticket):
    def apply(gateway, name):
        row = qa["executions"][name]
        return gateway.match("venue", ticket.ref, row["execution_id"],
                             int(row["quantity_delta"]), row["price"])
    return apply
