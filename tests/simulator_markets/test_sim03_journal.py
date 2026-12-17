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
    for t in trials:
        data = s.evidence(t.ref)
        print("SIM03-EVIDENCE", encode(dict(
            case=case, ref=t.ref, instance=data["instance"], scope=data["scope"],
            version=data["version"], proof=asdict(data["proof"]), accepted=asdict(data["accepted"]),
            records=data["records"], raw_hex=[e.hex() for e in data["events"]],
            lost_ack=data["lost_ack"], confirmations=t.facts("confirmation"),
            counts=s.counts()[t.ref], account=cut)).decode())


@pytest.mark.parametrize("first", [0, 1])
def test_x1_has_one_account_owner(lab, first):
    s, trials = lab()
    for t in trials:
        assert t.oms.dispatch(t.lease) == "ACCEPTED"
    args = [(trials[0].ref, "X1", 4, 999), (trials[1].ref, "X1", 100, 1995)]
    original = s.match(*args[first])
    assert s.match(*args[first]) == original
    with pytest.raises(ValueError, match="EXECUTION_CONFLICT"):
        s.match(*args[1 - first])
    assert s.counts()[trials[first].ref]["fills"] == 1
    other = trials[1 - first].ref
    assert not s.evidence(other)["fills"] and s.head(other).position == 7
    assert s.lookup(other) and s.counts()[other]["fills"] == 0


@pytest.mark.parametrize("change", [
    lambda p: None,
    lambda p: replace(p, hashes=dict(p.hashes, risk="unbound")),
    lambda p: replace(p, origin=dict(p.origin, qty=1)),
    lambda p: replace(p, observation=replace(p.observation, revoked=True)),
    lambda p: replace(p, observation=replace(p.observation, now=p.grant.expires_at)),
    lambda p: replace(p, consumption=dict(p.consumption, consumed_by="other")),
    lambda p: replace(p, state=dict(p.state, reserved=0)),
    lambda p: replace(p, state=dict(p.state, lease=dict(p.state["lease"], epoch=2))),
    lambda p: replace(p, work=dict(p.work, ref="other")),
    lambda p: replace(p, attempt=dict(p.attempt, instance="replacement")),
    lambda p: replace(p, attempt=dict(p.attempt, hash="other")),
    lambda p: replace(p, grant=replace(p.grant, epoch=2)),
    lambda p: replace(p, review=replace(p.review, grant_digest="other")),
    lambda p: replace(p, review=replace(p.review, entitled=False)),
    lambda p: replace(p, review=replace(p.review, healthy=False)),
    lambda p: replace(p, review=replace(p.review, now=shift(p.review.now, 1))),
], ids=["missing", "risk", "origin", "revoked", "expired", "consumed", "reserve", "lease",
        "work", "instance", "attempt", "grant", "digest", "entitlement", "health", "clock"])
def test_source_checks_after_guard(lab, change):
    s, (t, _) = lab()
    t.change = change
    assert t.oms.dispatch(t.lease) == "UNKNOWN"
    counts = s.counts()[t.ref]
    assert counts["calls"] == counts["guards"] == 1
    assert counts["submissions"] == counts["acceptances"] == 0
    assert s.lookup(t.ref) is None and not t.facts("mapping")
    assert t.oms.dispatch(t.lease) == "NOT_READY"


def test_rollback_requires_new_barrier(lab):
    s, (t, _) = lab("LOSE_ACK")
    assert t.oms.dispatch(t.lease) == "UNKNOWN"
    s.match(t.ref, "X1", 4, 999)
    s.reconnect(t.ref)
    t.db.execute("ALTER TABLE oms_fact ADD CONSTRAINT interrupt CHECK(kind <> 'confirmation')")
    with pytest.raises(psycopg.errors.CheckViolation):
        t.oms.recover()
    t.db.execute("ALTER TABLE oms_fact DROP CONSTRAINT interrupt")
    old = s.head(t.ref)
    assert old.position == 9 and not any(t.facts(k) for k in ("mapping", "fill", "confirmation"))
    with t.connect() as db:
        assert t.open(db).recover() == "OPEN"
    cut = Snapshot(**t.facts("confirmation")[0])
    verify_append(old, s.head(t.ref), s.lookup(t.ref).ticket, cut.records)
    assert cut.records[-1]["content"] == cut.records[-2]["content"]
    assert len(t.facts("fill")) == 1 and s.counts()[t.ref]["submissions"] == 1


def test_seven_streams_are_current_detached_and_bound(lab):
    s, (t, other) = lab()
    ref = t.ref
    assert t.oms.dispatch(t.lease) == other.oms.dispatch(other.lease) == "ACCEPTED"
    a = s.lookup(ref)
    before = s.head(ref)
    cut = s.query(ref, 7)
    verify_append(before, s.head(ref), a.ticket, cut.records)
    verify_cut(cut, t.facts("origin")[0], asdict(a), 7, None, {})
    assert s.complete(ref, cut, 7)
    with pytest.raises(ValueError, match="INCOMPLETE_ACCOUNT"):
        s.account()
    for i in range(7):
        bad = deepcopy(cut)
        bad.pages.pop(i)
        bad.manifest["hashes"] = list(map(digest, bad.pages))
        assert not s.complete(ref, bad, 7)
    cut.pages[5]["rows"][0][1] += 1
    cut.manifest["hashes"] = list(map(digest, cut.pages))
    assert not s.complete(ref, cut, 7)
    assert not s.complete(other.ref, cut, 7)
    old = s.query(ref, 7)
    now = s.query(ref, 7)
    assert not s.complete(ref, old, 7) and s.complete(ref, now, 7)
    with pytest.raises(ValueError, match="INVALID_BARRIER"):
        s.query(ref, 6)
    s.cancel(ref)
    assert not s.complete(ref, now, 7)
    assert not s.verify(ref, dict(event_id="E", report_id="M", fill={"execution_id": "X1"}))
    s.match(ref, "X1", 4, 999)
    data = s.evidence(ref)
    callback = dict(event_id="E", report_id="M", fill=data["fills"]["X1"])
    assert s.verify(ref, callback) and not s.verify(other.ref, callback)
    callback["fill"]["price_minor"] = 995
    assert not s.verify(ref, callback)
    a.ticket.clear()
    data["records"].clear()
    assert s.lookup(ref).ticket["ref"] == ref and s.head(ref).position == 11


def test_reject_never_creates_acceptance(lab):
    s, (t, _) = lab("REJECT")
    assert t.oms.dispatch(t.lease) == "UNKNOWN"
    assert json.loads(s.replay(t.ref, (1,))[0])["status"] == "SIM_REJECT"
    assert s.lookup(t.ref) is None and s.terminal(t.ref).outcomes
    assert t.oms.recover() == "UNKNOWN"
    assert s.counts()[t.ref]["acceptances"] == 0
    with pytest.raises(ValueError):
        s.match(t.ref, "X1", 1, 999)


def test_wrong_source_zero_reads_and_timeout(lab):
    s, (t, _) = lab("LOSE_ACK")
    assert t.oms.dispatch(t.lease) == "UNKNOWN"
    other = Source(s.generation, [t.binding], t.read, lambda ref: t.now)
    t.source = other
    before = other.counts()
    with t.connect() as db:
        restarted = t.open(db)
        t.now = shift(t.now, 29999)
        assert restarted.recover() == "UNKNOWN"
        t.now = shift(t.now, 1)
        assert restarted.recover() == "NEEDS_REVIEW"
    assert before == other.counts() and s.counts()[t.ref]["calls"] == 1


def test_interrupted_match_never_exposes_partial_publication(lab, monkeypatch):
    from backend.simulator.markets import journal

    s, (t, _) = lab()
    assert t.oms.dispatch(t.lease) == "ACCEPTED"
    ref = t.ref
    original = s.evidence(ref)
    append = journal.record

    def interrupt(position, kind, identity, content):
        if kind == "STATUS":
            raise InterruptedError
        return append(position, kind, identity, content)

    with monkeypatch.context() as patch:
        patch.setattr(journal, "record", interrupt)
        with pytest.raises(InterruptedError):
            s.match(ref, "X1", 10, 1000)
    assert s.evidence(ref) == original and s.counts()[ref]["fills"] == 0
    with pytest.raises(ValueError, match="SEQUENCE_INVALID"):
        s.replay(ref, (2,))
    s.match(ref, "X2", 4, 999)
    s.match(ref, "X3", 6, 1000)
    assert t.oms.recover() == "FILLED"
    assert s.counts()[ref]["fills"] == len(t.facts("fill")) == 2
    assert t.facts("confirmation")[0]["pages"][5]["rows"] == [["USD", 90004]]


@pytest.mark.parametrize("field", ["instance", "generation", "account_id", "environment", "route",
                                   "authorization_id", "attempt"])
def test_ticket_must_be_original(lab, monkeypatch, field):
    s, (t, _) = lab()
    submit = s.submit

    def changed(ticket, guard):
        ticket[field] = "other"
        return submit(ticket, guard)

    monkeypatch.setattr(s, "submit", changed)
    assert t.oms.dispatch(t.lease) == "UNKNOWN"
    assert s.lookup(t.ref) is None and s.counts()[t.ref]["submissions"] == 0


def test_revocation_in_guard_prevents_submission(lab, monkeypatch):
    s, (t, _) = lab()
    submit = s.submit

    def revoke(ticket, guard):
        t.ctx = replace(t.ctx, revoked=True)
        return submit(ticket, guard)

    monkeypatch.setattr(s, "submit", revoke)
    assert t.oms.dispatch(t.lease) == "UNKNOWN"
    assert t.stages == ["T1", "T2", "CALL", "H3"]
    assert s.counts()[t.ref]["guards"] == 1 and s.counts()[t.ref]["submissions"] == 0
    assert not t.facts("mapping") and not t.facts("release")


def test_replay_cannot_reenter_guard_or_replace_mapping(lab):
    s, (t, _) = lab()
    assert t.oms.dispatch(t.lease) == "ACCEPTED"
    accepted = s.lookup(t.ref)
    with pytest.raises(ValueError, match="ALREADY_ATTEMPTED"):
        s.submit(accepted.ticket, lambda: pytest.fail("second guard"))
    assert s.lookup(t.ref) == accepted
    counts = s.counts()[t.ref]
    assert counts["calls"] == 2 and counts["acceptances"] == counts["submissions"] == 1
