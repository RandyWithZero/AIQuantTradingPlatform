"""Use an independent SIMULATOR plan. Never turn a gateway ACK into an H7 proof."""
import json
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from backend.data.outbox import digest
from backend.oms.market import Request
from backend.oms.proof import callback_bounds, verify_cut
from backend.oms.stock import Orders
from backend.simulator.markets.evidence import Config, Grant, Order, Review
from backend.simulator.markets.gateway import Gateway
from tests.oms.conftest import Source, Trial, connect
from tests.oms.test_recovery_boundaries import hint
from tests.oms.test_stock import race

from .plan import STOCKS, frozen, quote, report, risk


def experiment(db, route):
    """Independent OMS-only approval. It is not issued by the market risk gate."""
    t = Trial(route, db)
    plan = frozen(route, "FULL")
    t.ref = plan["intent"]
    t.request = Request(route, t.ref, plan["reservation_key"], t.case["expires_at"], quote("Q-" + route))
    assert digest(t.request.body()) == plan["oms_sha256"]
    t.approval = replace(t.approval, intent_hash=plan["oms_sha256"], risk_version=1,
                         decision_id="D-" + route, authorization_id="A-" + route,
                         reservation_id=plan["reservation_key"])
    return t


class GatewayTrial(Source):
    """Drive SIM-02 with a committed T2. Only raw response bytes are available."""
    def __init__(self, t, mode, scenario):
        super().__init__(t)
        self.mode = mode
        self.scenario = scenario
        self.gateway = None

    def resolve(self, principal):
        actions = {"worker1": ("submit", "read", "cancel"), "driver": ("control",)}
        return "SIMULATOR", "A", self.trial.route, principal, frozenset(actions[principal])

    def submit(self, ticket, guard):
        t, s = self.trial, self.scenario
        with self.lock:
            self.calls += 1
            assert self.calls == 1 and self.gateway is None
            assert guard() is True
            self.ticket = ticket
            [attempt] = t.facts("attempt")
            [used] = t.facts("consumption")
            [origin] = t.facts("origin")
            assert origin["approval"] == asdict(t.approval)
            assert origin["request"] == t.request.body()
            assert ticket["binding_hash"] == digest(origin)
            assert attempt["value"] == ticket["attempt"]
            assert ticket["instance"] == attempt["instance"] == self.instance_id
            assert ticket["generation"] == self.generation
            assert ticket["ref"] == t.ref
            assert used["authorization_id"] == ticket["authorization_id"] == t.approval.authorization_id
            assert used["consumed_by"] == ticket["attempt"]["attempt_id"]
            assert ticket["attempt"]["lease"] == asdict(t.lease)
            [hold] = s.gate.reservations
            assert hold.reservation_id == ticket["reservation_id"] == t.approval.reservation_id
            assert hold.reserved_cents == t.state()["reserved"] == t.case["reserve"]
            assert hold.intent_id == t.ref and s.gate.audit[-1].primary == "SIM_RECHECKED"
            order = Order(t.ref, t.route, t.request.quote, t.snap["qty"], t.snap["lots"], t.snap["price_minor"])
            plan = frozen(t.route, "FULL" if self.mode == "REJECT" else self.mode)
            assert order.digest() == plan["order_sha256"]
            assert order.raw == s.request.raw and plan["trace"] == t.snap["trace_id"]
            assert set(t.snap["stages"].values()) == {plan["market_ref"]}
            grant = Grant("synthetic-risk", plan["order_sha256"], used["authorization_id"],
                          used["consumed_by"], hold.reservation_id, t.lease.holder, t.lease.epoch,
                          t.approval.risk_version, t.start, t.approval.expires_at, t.lease.expires_at)
            review = Review(t.now, grant.digest(), t.lease.epoch, s.ctx.risk_version,
                            consumed=True, reserved=True, limits_ok=True, entitled=s.ctx.entitled,
                            healthy=s.ctx.healthy, revoked=s.ctx.revoked, frozen=s.ctx.frozen,
                            halted=s.ctx.kill_switch)
            fault = {"LOST": "LOSE_ACK", "REJECT": "REJECT"}.get(self.mode)
            self.gateway = Gateway(Config("SIMULATOR", "A", False, False, t.route),
                                   order, grant, review, self.resolve, fault=fault)
            self.grant = grant
            self.gateway.preflight("worker1", order)
            return self.gateway.submit("worker1", order)

    def lookup(self, ref):
        self.reads.append(ref)
        return self.gateway.query("worker1", ref).events[0]


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("mode", ["FULL", "LOST", "CANCEL", "REJECT"])
def test_raw_gateway_boundary(route, mode, db, account):
    t, s = experiment(db, route), risk(route)
    source = GatewayTrial(t, mode, s)
    plan = frozen(route, "FULL" if mode == "REJECT" else mode)

    def observe(stage, fence, presented):
        if stage == "CALL":
            assert s.gate.before_call(route, s.request).primary == "SIM_RECHECKED"
        return t.observe(stage, fence, presented)

    def worker(connection):
        return Orders(connection, observe, source, lambda: t.now, lambda: connect(t.schema))

    a = worker(db)
    assert a.recover() == "EMPTY"
    for risk_code, intake in (("SIM_RESERVED", "CREATED"), ("REPLAY", "REPLAY"), ("REPLAY", "REPLAY")):
        audit = s.gate.enter(route, s.request)
        assert audit.primary == risk_code and audit.request_hash == plan["risk_sha256"]
        assert audit.quote_hash == plan["quote_sha256"]
        assert a.intake(t.request) == intake
    assert a.receive(t.ref) == "ACK" and a.install_lease(t.lease) == "INSTALLED"
    with connect(t.schema) as second:
        b = worker(second)
        assert race(lambda: a.dispatch(t.lease), lambda: b.dispatch(t.lease)) == ["NOT_READY", "UNKNOWN"]
    assert t.stages == ["T1", "T2", "CALL", "H3"]
    gateway = source.gateway
    if mode == "LOST":
        with pytest.raises(ConnectionError, match="DISCONNECTED"):
            gateway.query("worker1", t.ref)
    if mode == "CANCEL":
        gateway.cancel("worker1", t.ref)
    if mode != "REJECT":
        fill = gateway.match("driver", t.ref, plan["execution_id"], plan["qty_delta"], plan["price_minor"])
        if mode == "CANCEL":
            gateway.confirm_cancel("driver", t.ref)
        if mode == "LOST":
            gateway.reconnect("driver")
    snap = gateway.query("worker1", t.ref)
    assert gateway.complete("worker1", t.ref, snap)
    events = list(map(json.loads, snap.events))
    assert all(e["attempt_id"] == source.grant.attempt_id and e["order_id"] == source.grant.digest()
               and e["quote_digest"] == plan["quote_sha256"] and e["market_ref"] == plan["market_ref"]
               and e["order_ref"] == t.ref and e["contract_id"] == route for e in events)
    expected = {"LOST": ["ACK", "PARTIAL"], "FULL": ["ACK", "FILLED"], "REJECT": ["SIM_REJECT"],
                "CANCEL": ["ACK", "CANCEL_PENDING", "PARTIAL", "CANCELLED"]}
    assert [e["status"] for e in events] == expected[mode]
    if mode != "REJECT":
        assert snap.events[plan["sequence"] - 1] == fill
        assert snap.position_shares == plan["qty_delta"]
        assert json.loads(fill)["gross_minor"] == plan["qty_delta"] * plan["price_minor"]
        if mode == "LOST":
            assert gateway.replay("worker1", t.ref, (2, 1, 2)) == (fill, snap.events[0], fill)
        # Separate negative control. An actual raw ACK is not a Core proof.
        before = account.step()
        account.send(dict(callback="raw-" + route, route=route, source="LOCAL_SIM",
                          acceptance=snap.events[0], raw=fill))
        after = account.step()
        assert after["code"] == after["frozen"] == "ACCEPTANCE_MISMATCH"
        assert before["balances"] == after["balances"]
        report(route + "-" + mode + "-RAW-CORE", result=after)
    assert a.recover() == "UNKNOWN" and a.dispatch(t.lease) == "NOT_READY"
    assert source.calls == len(t.facts("attempt")) == len(t.facts("consumption")) == 1
    assert t.state()["frozen"] and t.state()["reserved"] == t.case["reserve"]
    assert not any(t.facts(k) for k in ("mapping", "confirmation", "fill", "release"))
    transitions = db.execute(
        "SELECT seq,action,result,snapshot FROM oms_audit ORDER BY seq").fetchall()
    report(route + "-" + mode, transitions=transitions, origin=t.facts("origin")[0],
           attempt=t.facts("attempt")[0], consumption=t.facts("consumption")[0],
           gate=list(map(asdict, s.gate.audit)), ticket=source.ticket,
           grant=asdict(source.grant), calls=source.calls, events=[raw.hex() for raw in snap.events],
           hashes=[sha256(raw).hexdigest() for raw in snap.events], state=t.state())


@pytest.mark.parametrize("route", STOCKS)
@pytest.mark.parametrize("mode", ["FULL", "LOST", "CANCEL", "GAP", "PREMATCH", "WRONGSOURCE", "TIMEOUT"])
def test_independent_oms_source(route, mode, db):
    """Positive H7 control, using only the OMS laboratory source."""
    t = experiment(db, route)
    a, source = t.orders, t.source
    assert a.recover() == "EMPTY"
    t.ready()
    if mode in ("WRONGSOURCE", "TIMEOUT"):
        source.fault = "CRASH"
        with pytest.raises(SystemExit):
            a.dispatch(t.lease)
        assert t.state()["status"] == "ATTEMPTED"
        source.fault = "TIMEOUT"
        if mode == "WRONGSOURCE":
            source.instance_id = "replacement"
            t.advance(20000)
            assert a.install_lease(replace(t.lease, holder="worker2", epoch=2)) == "UNKNOWN"
        for ms in (20000, 29999, 30000, 50000):
            t.advance(ms)
            status = a.recover()
            report(route + "-" + mode, ms=ms, status=status, reads=len(source.reads), state=t.state())
            assert status == ("UNKNOWN" if ms < 30000 else "NEEDS_REVIEW")
            assert len(source.reads) == (0 if mode == "WRONGSOURCE" else 1 if ms == 20000 else 2)
            assert t.state()["since"] == t.start
    else:
        source.fault = "LOST" if mode in ("LOST", "GAP", "PREMATCH") else None
        assert a.dispatch(t.lease) == ("UNKNOWN" if source.fault else "ACCEPTED")
        source.fault = None
        if mode == "PREMATCH":
            early = hint(t, 9)
            assert a.recover() == "UNKNOWN"
            actual = source.match("X1", t.case["partial"])
            assert early == actual and a.notify(actual) == "QUEUED"
            assert a.recover() == "UNKNOWN"
            revision = source.rows[-1]["content"]
            deliveries = {str(i): d for i, d in enumerate(t.facts("delivery"), 1)}
            bounds = callback_bounds(deliveries, 2, revision, 0)
            with pytest.raises(ValueError, match="CALLBACK_BEFORE_MATCH"):
                verify_cut(source.project(revision), t.facts("origin")[0], asdict(source.accepted),
                           revision, None, bounds)
            report(route + "-PREMATCH", error="CALLBACK_BEFORE_MATCH", state=t.state())
        else:
            plan = frozen(route, "LOST" if mode == "GAP" else mode)
            if mode == "CANCEL":
                source.cancel()
            cb = source.match(plan["execution_id"], plan["qty_delta"], plan["price_minor"])
            if mode == "CANCEL":
                source.finish("CANCELLED")
            if mode == "GAP":
                source.fault = "MISSING"
            for _ in range(3):
                assert a.notify(cb) == "QUEUED"
            expected = {"GAP": "UNKNOWN", "FULL": "FILLED", "CANCEL": "CANCELLED", "LOST": "OPEN"}
            assert a.recover() == a.recover() == expected[mode]
            report(route + "-" + mode + "-OMS", state=t.state(), fills=t.facts("fill"),
                   releases=t.facts("release"), confirmations=len(t.facts("confirmation")))
            if mode != "GAP":
                assert t.facts("fill") == [cb["fill"]] and len(t.facts("confirmation")) == 2
                assert t.state()["reserved"] == (t.case["remaining"] if mode == "LOST" else 0)
                assert [r["amount_minor"] for r in t.facts("release")] == (
                    [t.case["remaining"]] if mode == "CANCEL" else [])
                return
    assert source.calls == source.submissions == 1
    assert t.state()["frozen"] and t.state()["reserved"] == t.case["reserve"]
    assert not t.facts("release") and not t.facts("fill") and not t.facts("confirmation")
