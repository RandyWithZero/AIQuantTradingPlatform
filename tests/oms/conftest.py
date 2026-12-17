"""Independent synthetic observations. No access to real adapters."""

import json
import os
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from functools import wraps
from pathlib import Path
from threading import RLock
from uuid import uuid4

import psycopg
import pytest

from backend.data.outbox import digest
from backend.oms import store
from backend.oms.market import Approval, Observation, Request
from backend.oms.proof import Acceptance, JournalHead, Terminal
from backend.oms.stock import Orders
from backend.risk.dispatch import Lease
from backend.simulator.proof import Snapshot, record


ROOT = Path(__file__).resolve().parents[2]
DSN = "host=/run/data01 port=5432 dbname=data01_test user=data01_test connect_timeout=3"


def load(name):
    return json.loads((ROOT / name).read_bytes())


def connect(schema):
    return psycopg.connect(DSN, autocommit=True,
                           options=f"-c search_path={schema} -c timezone=UTC -c statement_timeout=8000")


@pytest.fixture
def db():
    if os.getenv("DATA01_OPS_TEST") != "1":
        pytest.skip("NOT RUN: requires isolated Ops PostgreSQL")
    schema = "oms_" + uuid4().hex
    with connect(schema) as db:
        db.execute(f"CREATE SCHEMA {schema}")
        store.initialize(db)
        yield db


def serialized(fn):
    @wraps(fn)
    def run(self, *args, **kwargs):
        with self.lock:
            return fn(self, *args, **kwargs)
    return run


class Source:
    """Test-only local authority with independent trade and balance projections."""

    def __init__(self, trial):
        self.trial = trial
        self.instance_id = str(uuid4())
        self.generation = "trial-1"
        self.lock = RLock()
        self.calls = self.submissions = 0
        self.reads, self.rows, self.fills = [], [], []
        self.accepted = None
        self.orders = self.mappings = ()
        self.terminal_reads = []
        self.fault = None
        self.status = "OPEN"
        self.cancelling = False
        self.shares = self.spent = 0

    @serialized
    def terminal(self, ref):
        """Read all four indexes, independently of the recovery lookup counter."""
        self.terminal_reads.append(ref)
        if self.fault == "TIMEOUT" or ref != self.trial.ref:
            raise TimeoutError
        outcomes = () if self.accepted is None else (self.accepted,)
        return Terminal(self.instance_id, self.generation, ref, outcomes,
                        tuple(r["position"] for r in self.rows), self.orders, self.mappings)

    @serialized
    def head(self, ref):
        assert ref == self.trial.ref
        return JournalHead(self.instance_id, self.generation, ref, len(self.rows), digest(self.rows))

    @serialized
    def append(self, kind, identity, value):
        self.rows.append(record(len(self.rows) + 1, kind, identity, value))

    def submit(self, ticket, guard):
        with self.lock:
            self.calls += 1
            assert guard() is True
            assert self.accepted is None
            if self.fault == "BEFORE":
                raise TimeoutError
            self.submissions += 1
            for i in range(6):
                self.append("MARKER", str(i), None)
            self.accepted = Acceptance(ticket, "O1", 7)
            self.orders, self.mappings = ("O1",), ((ticket["ref"], "O1"),)
            self.append("ACCEPTED", ticket["ref"], asdict(self.accepted))
            if self.fault == "LOST":
                raise TimeoutError
            if self.fault == "CRASH":
                raise SystemExit(37)
            return self.accepted

    @serialized
    def cancel(self):
        assert self.status == "OPEN"
        self.cancelling = True

    @serialized
    def finish(self, status):
        assert self.status == "OPEN" and (status != "CANCELLED" or self.cancelling)
        self.append("STATUS", "O1", status)
        self.status = status

    @serialized
    def match(self, execution, qty, price=None):
        assert self.status == "OPEN"
        if price is None:
            price = self.trial.snap["price_minor"]
        self.spent += price * qty
        self.shares += qty
        fill = dict(ticket=self.accepted.ticket, execution_id=execution, order_id="O1",
                    position=len(self.rows) + 1, qty_delta=qty, price_minor=price,
                    currency=self.trial.case["currency"], side="BUY", unit="SHARE", fee_minor=0)
        self.fills.append(fill)
        self.append("MATCH", execution, fill)
        if self.shares == self.trial.snap["qty"]:
            self.finish("FILLED")
        return dict(event_id="E" + execution, report_id="M" + execution, fill=deepcopy(fill))

    def verify(self, ref, callback):
        return ref == self.trial.ref and callback["fill"] in self.fills

    def lookup(self, ref):
        self.reads.append(ref)
        if self.fault == "TIMEOUT":
            raise TimeoutError
        return self.accepted if ref == self.trial.ref else None

    def project(self, revision):
        t, a = self.trial, self.accepted
        w = len(self.rows)
        order = dict(order_id="O1", ref=t.ref, status=self.status, cumulative=self.shares,
                     leaves=t.snap["qty"] - self.shares)
        ccy = t.case["currency"]
        streams = dict(outcomes=[asdict(a)], orders=[order], fills=self.fills, corrections=[],
                       positions=[[t.route, self.shares]], balances=[[ccy, t.case["cash"] - self.spent]],
                       unsettled=[[ccy, 0]])
        context = dict(version=2, generation=self.generation, ticket=a.ticket, revision=revision,
                       barrier=w, watermark=w, prefix=digest(self.rows))
        pages = [dict(context, stream=name, rows=data, index=0, next=None)
                 for name, data in streams.items()]
        return deepcopy(Snapshot(dict(context, hashes=list(map(digest, pages))), pages, self.rows))

    @serialized
    def query(self, ref, revision):
        assert ref == self.trial.ref
        self.append("BARRIER", ref, revision)
        result = self.project(revision)
        if self.fault == "MISSING":
            result.pages.pop()
        if self.fault == "GAP":
            result.records.pop(0)
        if self.fault == "CENT":
            result.pages[5]["rows"][0][1] += 1
            result.manifest["hashes"] = list(map(digest, result.pages))
        return result

    def complete(self, ref, cut, revision):
        return (self.fault != "STALE" and ref == self.trial.ref and
                digest(asdict(cut)) == digest(asdict(self.project(revision))))


class Trial:
    def __init__(self, route, db):
        self.db, self.route = db, route
        self.schema = db.execute("SELECT current_schema()").fetchone()[0]
        self.snap = snap = load("contracts/market-v2/examples.json")[route]
        self.case = case = load("fixtures/synthetic/oms/stocks.json")[route]
        assert snap["binding"]["calendar_version"] == case["calendar"]
        self.start = self.now = snap["as_of"]
        self.ref = case["intent_id"]
        book = load("tests/data/market_quotes.json")["books"][route]
        quote = dict(snapshot=snap, snapshot_id=case["id"], **book, received_at=self.start,
                     available_at=self.start, license="SYNTHETIC_ONLY", adjustment_version="raw-v1",
                     delayed=False)
        self.request = Request(route, self.ref, case["key"], case["expires_at"],
                               json.dumps(quote, sort_keys=True).encode())
        self.lease = Lease("worker1", 1, case["lease_end"])
        self.approval = Approval("SYNTHETIC_RISK", digest(self.request.body()), "D1", "A1", "R1",
                                 self.start, case["expires_at"], 7, case["currency"], case["reserve"],
                                 case["cash"], "trial-1")
        self.stages = []
        self.deny = None
        self.source = Source(self)
        self.orders = self.open(db)

    def advance(self, ms):
        dt = datetime.fromisoformat(self.start) + timedelta(milliseconds=ms)
        self.now = dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")

    def observe(self, stage, fence, presented):
        self.stages.append(stage)
        if stage in ("CALL", "H3"):
            assert fence.attempt == presented and fence.consumed_by == presented.attempt_id
        return Observation(self.approval, self.now, stage != self.deny, False, False, False)

    def open(self, db):
        return Orders(db, self.observe, self.source, lambda: self.now, lambda: connect(self.schema))

    def ready(self):
        o = self.orders
        assert o.intake(self.request) == "CREATED"
        assert o.receive(self.ref) == "ACK"
        assert o.install_lease(self.lease) == "INSTALLED"

    def state(self):
        return self.db.execute("SELECT state FROM oms_control").fetchone()[0]

    def facts(self, kind):
        return [r[0] for r in self.db.execute(
            "SELECT body FROM oms_fact WHERE kind=%s ORDER BY identity", (kind,))]


@pytest.fixture(params=["US-S", "HK-S"])
def trial(request, db):
    return Trial(request.param, db)


@pytest.fixture
def other(trial):
    with connect(trial.schema) as second:
        yield trial.open(second)
