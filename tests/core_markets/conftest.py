"""Private isolated PostgreSQL fixture. No shared migration or external DSN."""

import json
import os
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from backend.core.markets.journal import Access, receive, recover


EXAMPLES = json.loads(Path("contracts/market-v2/examples.json").read_bytes())
ACCESS = Access(("SIMULATOR", "A"), True, False, False)
DSN = "host=/run/data01 port=5432 dbname=data01_test user=data01_test connect_timeout=3"
DDL = """
CREATE TABLE core_account (
    environment text PRIMARY KEY CHECK (environment='SIMULATOR'),
    account_id text NOT NULL CHECK (account_id='A'),
    received int NOT NULL DEFAULT 0,
    applied int NOT NULL DEFAULT 0 CHECK (applied BETWEEN 0 AND received),
    chain text NOT NULL DEFAULT '',
    seal text NOT NULL DEFAULT '',
    hold text
);
INSERT INTO core_account(environment,account_id) VALUES ('SIMULATOR','A');
CREATE TABLE core_delivery (
    number int PRIMARY KEY, callback text NOT NULL, route text NOT NULL,
    source text NOT NULL, acceptance bytea, raw bytea NOT NULL
);
CREATE TABLE core_receipt (
    number int PRIMARY KEY REFERENCES core_delivery(number), audit jsonb NOT NULL
);
CREATE UNIQUE INDEX one_booking ON core_receipt ((audit->>'execution_id'))
    WHERE audit->>'code'='BOOKED';
CREATE UNIQUE INDEX one_release ON core_receipt ((audit->>'reservation_id'))
    WHERE audit->>'code'='RELEASE';
"""


def wire(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


class Account:
    def __init__(self, db, schema):
        self.db = db
        self.schema = schema
        self.access = ACCESS
        self.dsn = DSN

    def connect(self):
        return psycopg.connect(DSN, autocommit=True, options=f"-c search_path={self.schema}")

    def send(self, delivery, **changes):
        with self.db.transaction():
            return receive(self.db, ACCESS, **(delivery | changes))

    def snapshot(self, delivery):
        # Separate trusted test adapter. No authority derived from the document.
        reviewer = Access(("SIMULATOR", "A"), True, False, False, verified_snapshot=True)
        with self.db.transaction():
            return receive(self.db, reviewer, **delivery)

    def step(self):
        with self.db.transaction():
            return recover(self.db, ACCESS)

    def audit(self):
        return [r[0] for r in self.db.execute("SELECT audit FROM core_receipt ORDER BY number")]


@pytest.fixture
def account():
    if os.getenv("DATA01_OPS_TEST") != "1":
        pytest.skip("NOT RUN: requires Ops isolated PostgreSQL")
    schema = "market_" + uuid4().hex
    with psycopg.connect(DSN, autocommit=True) as db:
        assert db.info.host == "/run/data01"
        db.execute(f"CREATE SCHEMA {schema}")
        db.execute(f"SET search_path TO {schema}")
        db.execute(DDL)
        yield Account(db, schema)


@pytest.fixture(params=["US-S", "HK-S"])
def stock(request):
    return Scenario(request.param)


class Scenario:
    def __init__(self, route):
        us = route == "US-S"
        self.route = route
        self.currency = "USD" if us else "HKD"
        self.qty = 4 if us else 100
        self.price = 995 if us else 1995
        self.full = 10 if us else 200
        self.limit = 1000 if us else 2000
        sample = EXAMPLES[route]
        at = sample["as_of"]
        quote = dict(snapshot=sample, snapshot_id="Q-" + route, license="SYNTHETIC_ONLY",
                     adjustment_version="raw-v1", delayed=False, received_at=at,
                     available_at=at, bid_minor=999 if us else 1995, ask_minor=self.limit)
        self.binding = dict(environment="SIMULATOR", account_id="A", contract_id=route,
                            currency=self.currency, side="BUY", qty_unit="SHARE",
                            intent_id="I-" + route, client_order_ref="I-" + route,
                            decision_id="D-" + route, order_id="O-" + route,
                            reference=sample["stages"]["ExecutionReport"],
                            quote_hash=sha256(wire(quote)).hexdigest())
        self.proof = dict(**self.binding, source="LOCAL_SIM", authorization_id="A-" + route,
                          reservation_id="R-" + route, attempt_id="T-" + route, qty=self.full,
                          limit_minor=self.limit, consumed=True, mapped=True, outcome="ACCEPTED")

    def delivery(self, body, source="LOCAL_SIM"):
        return dict(route=self.route, source=source, callback="CB-" + self.route,
                    acceptance=wire(self.proof), raw=wire(self.binding | body))

    def fill(self, n=1, **changes):
        name = self.route + str(n)
        return self.delivery(dict(kind="FILL", execution_id="X" + name, event_id="E" + name,
                                  report_id="M" + name, sequence=n, fee_minor=0,
                                  price_minor=self.price,
                                  qty_delta=self.qty if n == 1 else self.full - self.qty) | changes)

    def cut(self, cancel=True, **changes):
        us = self.route == "US-S"
        body = dict(snapshot_id="W15", reservation_id="R-" + self.route,
                    status="CANCELLED" if cancel else "OPEN",
                    executions={"X" + self.route + "1": dict(
                        contract_id=self.route, qty_delta=self.qty, price_minor=self.price)},
                    cash={"USD": 96020 if us else 100000, "HKD": 1000000 if us else 800500},
                    shares={"US-S": 4 if us else 0, "HK-S": 0 if us else 100},
                    reserved={"USD": 6000 if us and not cancel else 0 if us else 10000,
                              "HKD": 400000 if us else 0 if cancel else 200000})
        return self.delivery(body | changes, "VERIFIED_SNAPSHOT")


@pytest.fixture
def hong_kong():
    return Scenario("HK-S")
