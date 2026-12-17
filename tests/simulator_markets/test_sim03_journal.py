"""Real OMS dispatch and committed T2 reads on a shared local synthetic source."""

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from backend.data.outbox import digest
from backend.oms import store
from backend.oms.market import Approval, Observation, Request
from backend.oms.proof import acceptance, verify_append, verify_cut
from backend.oms.stock import Orders
from backend.options.chain import Context
from backend.risk.dispatch import Lease
from backend.risk.markets.checks import Evidence, Request as RiskRequest
from backend.risk.markets.gate import MarketGate
from backend.risk.model import Limits, Mandate, Portfolio, Session
from backend.simulator.markets.evidence import DOMAIN, Config, Grant, Order, Review, encode
from backend.simulator.markets.handoff import Binding, Handoff
from backend.simulator.markets.journal import Source
from backend.simulator.proof import Snapshot

ROOT = Path(__file__).resolve().parents[2]
DSN = "host=/run/data01 port=5432 dbname=data01_test user=data01_test connect_timeout=3"
POLICY = sha256(b"fixed-synthetic-cash-only").hexdigest()
GENERATION = "journal-1"
JOIN = json.loads(Path(__file__).with_name("join.json").read_bytes())


def shift(at, ms):
    dt = datetime.fromisoformat(at) + timedelta(milliseconds=ms)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


class Trial:
    def __init__(self, route, stack, fault):
        self.route, self.ref = route, "I-" + route
        self.schema = "sim_" + uuid4().hex
        self.db = stack.enter_context(self.connect())
        self.db.execute(f"CREATE SCHEMA {self.schema}")
        store.initialize(self.db)
        self.reader = stack.enter_context(self.connect())
        self.stages = []
        snap = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())[route]
        book = json.loads((ROOT / "tests/data/market_quotes.json").read_bytes())["books"][route]
        self.now = at = snap["as_of"]
        raw = encode(dict(snapshot=snap, snapshot_id="Q-" + route, received_at=at, available_at=at,
                          license="SYNTHETIC_ONLY", delayed=False, adjustment_version="raw-v1", **book))
        expiry = shift(at, 60000)
        self.lease = Lease("worker1", 1, shift(at, 120000))
        request = Request(route, self.ref, "R-" + route, expiry, raw)
        order = Order(self.ref, route, raw, snap["qty"], snap["lots"], snap["price_minor"])
        self.binding = Binding(Config(*DOMAIN, False, False, route), order, request, fault)
        self.risk = RiskRequest(request.key, self.ref, "run", "v2", expiry, sha256(raw).hexdigest(), raw)
        rule = snap["binding"]
        currency = rule["currency"]
        limits = Limits(500, 1200000, 600, 1300000, 7500, 10, 5000, 10000, 5)
        mandate = Mandate(DOMAIN, "run", "v2", rule["market"], rule["instrument_id"], "STOCK", "BUY",
                          "LIMIT", "DAY", currency, rule["tick_minor"], 0, shift(at, -10), expiry,
                          1, POLICY, limits)
        portfolio = Portfolio(DOMAIN, "snapshot", at, currency, 100000 if currency == "USD" else 1000000,
                              0, 0, (), 0, 0, 0, True)
        boundary = Context(*DOMAIN, True, True, True, "2.0.0", False, False)
        self.ctx = Evidence(Session(boundary, "sim", "RISK", "ENTRY"), at, 0, (raw,), mandate,
                            portfolio, 1, POLICY, True, True, True, True, True, False, False, False)
        self.change = lambda proof: proof

    def connect(self):
        return psycopg.connect(DSN, autocommit=True,
                               options=f"-c search_path={self.schema} -c timezone=UTC -c statement_timeout=8000")

    def open(self, db):
        return Orders(db, self.observe, self.source, lambda: self.now, self.connect)

    def ready(self, source, gate):
        self.source, self.gate = source, gate
        self.oms = self.open(self.db)
        entry = gate.enter(self.route, self.risk)
        assert entry.primary == "SIM_RESERVED"
        self.hashes = dict(quote=entry.quote_hash, risk=entry.request_hash,
                           oms=digest(self.binding.request.body()), order=self.binding.order.digest())
        # Synthetic issuer indexes a successful real ENTRY. No D/A/R plan placeholders.
        self.approval = Approval("SYNTHETIC_RISK", self.hashes["oms"], str(uuid4()), str(uuid4()),
                                 next(h.reservation_id for h in gate.reservations if h.intent_id == self.ref),
                                 entry.at, self.risk.expires_at, self.ctx.risk_version,
                                 self.ctx.portfolio.currency, entry.reserved_delta,
                                 self.ctx.portfolio.cash_cents, GENERATION)
        assert [self.oms.intake(self.binding.request) for _ in range(3)] == ["CREATED", "REPLAY", "REPLAY"]
        assert self.oms.receive(self.ref) == "ACK"
        assert self.oms.install_lease(self.lease) == "INSTALLED"

    def observe(self, stage, fence, presented):
        self.stages.append(stage)
        if stage == "CALL":
            audit = self.gate.before_call(self.route, self.risk)
            passed = audit.primary == "SIM_RECHECKED"
        else:
            audit = self.gate.enter(self.route, self.risk)
            passed = audit.primary == "REPLAY"
        if stage == "H3":
            assert presented.attempt_id == fence.consumed_by
            self.h3 = audit
        b = self.ctx.session.boundary
        return Observation(self.approval, audit.at, passed, self.ctx.revoked, b.live_enabled, b.allow_options)

    def facts(self, kind):
        return [row[0] for row in self.reader.execute("SELECT body FROM oms_fact WHERE kind=%s", (kind,))]

    def read(self):
        # Independent connection sees committed T2 while CALL holds the account lock.
        origin, work, attempt, consumption = (self.facts(k)[0] for k in
                                               ("origin", "work", "attempt", "consumption"))
        state = self.reader.execute("SELECT state FROM oms_control").fetchone()[0]
        lease, ctx, a = state["lease"], self.ctx, self.approval
        grant = Grant("synthetic-risk", self.hashes["order"], a.authorization_id,
                      attempt["value"]["attempt_id"], a.reservation_id, lease["holder"], lease["epoch"],
                      a.risk_version, a.valid_from, a.expires_at, lease["expires_at"])
        passed = self.h3.primary == "REPLAY" and self.h3.request_hash == self.hashes["risk"]
        review = Review(self.now, grant.digest(), lease["epoch"], ctx.risk_version,
                        consumption["consumed_by"] == grant.attempt_id, state["reserved"] == a.amount_minor,
                        passed, ctx.entitled, ctx.healthy, ctx.revoked, ctx.frozen, ctx.kill_switch)
        b = ctx.session.boundary
        obs = Observation(a, self.h3.at, passed, ctx.revoked, b.live_enabled, b.allow_options)
        return self.change(Handoff(origin, work, attempt, consumption, state, obs, self.hashes, grant, review))

    def dispatch(self):
        with self.connect() as db, ThreadPoolExecutor(2) as pool:
            futures = [pool.submit(o.dispatch, self.lease) for o in (self.oms, self.open(db))]
            results = [f.result() for f in futures]
        results.remove("NOT_READY")
        return results[0]


@pytest.fixture
def lab():
    if os.getenv("DATA01_OPS_TEST") != "1":
        pytest.skip("NOT RUN: requires isolated Ops PostgreSQL")
    with ExitStack() as stack:
        def start(fault=None):
            trials = [Trial(route, stack, fault) for route in ("US-S", "HK-S")]
            refs = {t.ref: t for t in trials}

            def risk(stage, route):
                t = refs["I-" + route]
                role = "EXECUTOR" if stage == "CALL" else "RISK"
                return replace(t.ctx, now=t.now, session=replace(t.ctx.session, operation=stage, role=role))

            gate = MarketGate(risk)
            source = Source(GENERATION, [t.binding for t in trials], lambda ref: refs[ref].read(),
                            lambda ref: refs[ref].now)
            for t in trials:
                t.ready(source, gate)
            return source, trials
        yield start


@pytest.mark.parametrize("case", ["FULL", "LOST", "CANCEL"])
def test_two_markets(lab, case):
    s, trials = lab("LOSE_ACK" if case == "LOST" else None)
    plans = {p["route"]: p for p in JOIN if p["scenario"].endswith("-" + case)}
    assert len({p["execution_id"] for p in JOIN}) == 6
    for t in trials:
        plan, ref = plans[t.route], t.ref
        assert t.hashes == {key: plan[key + "_sha256"] for key in t.hashes}
        assert plan["intent"] == ref and plan["reservation_key"] == t.risk.key
        assert t.dispatch() == ("UNKNOWN" if case == "LOST" else "ACCEPTED")
        assert t.stages == ["T1", "T2", "CALL", "H3"]
        if case == "CANCEL":
            s.cancel(ref)
        x = plan["execution_id"]
        raw = s.match(ref, x, plan["qty_delta"], plan["price_minor"])
        if case == "LOST":
            assert not t.facts("mapping")
            with pytest.raises(ConnectionError):
                s.lookup(ref)
            assert t.oms.recover() == "UNKNOWN"
            s.reconnect(ref)
            assert s.replay(ref, (2, 1, 2)) == (raw, s.replay(ref, (1,))[0], raw)
        data = s.evidence(ref)
        a, proof = s.lookup(ref), data["proof"]
        assert data["scope"] == tuple(plan["source_scope"])
        assert data["records"][6]["content"] == asdict(a)
        assert [r["identity"].split("-")[0] for r in data["records"][:6]] == [
            "BOUND", "ORIGIN", "ATTEMPT", "CONSUMED", "GRANT", "REVIEW"]
        assert a.order_id == proof.grant.digest() and a.position == 7
        ack = data["events"][0]
        with pytest.raises(ValueError, match="ACCEPTANCE_MISSING"):
            acceptance(ack, a.ticket)
        assert not s.verify(ref, ack)
        assert json.loads(ack)["sequence"] == 1 and json.loads(ack)["status"] == "ACK"
        assert raw == data["events"][plan["sequence"] - 1]
        fill = data["fills"][x]
        assert fill["position"] == 8
        event = json.loads(raw)
        assert event["order_id"] == a.order_id and event["source"] == "SIM-02"
        assert event["trace_id"] == plan["trace"] and event["market_ref"] == plan["market_ref"]
        for key in ("execution_id", "qty_delta", "price_minor"):
            assert event[key] == plan[key] == fill[key]
        assert t.oms.notify(dict(event_id="E", report_id="M", fill=fill)) == "QUEUED"
        assert not t.facts("fill")
        assert t.oms.recover() == ("FILLED" if case == "FULL" else "OPEN")
        assert t.facts("mapping") == [asdict(a)] and t.facts("fill") == [fill]
        assert t.oms.dispatch(t.lease) == "NOT_READY"
        print("SIM03", case, t.route, s.instance_id, a.order_id, x, sha256(ack).hexdigest(),
              sha256(raw).hexdigest(), s.counts()[ref])
    cut = s.account()
    assert s.complete_account(cut)
    assert cut["cash"] == ({"USD": 90000, "HKD": 600000} if case == "FULL"
                           else {"USD": 96004, "HKD": 800500})
    assert cut["shares"] == ({"US-S": 10, "HK-S": 200} if case == "FULL" else {"US-S": 4, "HK-S": 100})
    assert cut["reserved"] == ({"USD": 0, "HKD": 0} if case == "FULL" else {"USD": 6000, "HKD": 200000})
    assert set(cut["executions"]) == {p["execution_id"] for p in plans.values()}
    print("SIM03 account", case, cut["cash"], cut["shares"], cut["reserved"])
    if case == "CANCEL":
        for t in reversed(trials):
            s.confirm_cancel(t.ref)
            assert not s.complete_account(cut)
            for _ in range(2):
                assert t.oms.recover() == "CANCELLED"
            assert len(t.facts("release")) == 1
            assert [json.loads(e)["status"] for e in s.evidence(t.ref)["events"]] == [
                "ACK", "CANCEL_PENDING", "PARTIAL", "CANCELLED"]
            cut = s.account()
            assert cut["reserved"] == {"USD": 6000 if t.route == "HK-S" else 0, "HKD": 0}
            assert s.complete_account(cut)
    for counts in s.counts().values():
        assert all(counts[k] == 1 for k in ("calls", "guards", "submissions", "acceptances", "fills"))
