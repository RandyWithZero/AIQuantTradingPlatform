"""Synthetic coordinator. Only the issuer may produce Approval, Observation, Grant or Review."""
import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from hashlib import sha256
from threading import Barrier, Lock
from uuid import uuid4

import pytest

from backend.data.outbox import SCOPE, digest
from backend.oms import market as oms
from backend.oms.proof import Terminal
from backend.risk.dispatch import Attempt, Fence, Lease
from backend.risk.markets.checks import recovery_access
from backend.risk.markets.issuance import Locked, Source, Submission
from backend.risk.markets.issuer import Counts, StockIssuer
from backend.risk.model import Session
from backend.simulator.markets.evidence import Order, encode


EXPECTED = {
    "US-S": (
        "8166d8532dc6c8a92cd12c06b30343fb5a47c70717a0ed4f6dd87cb305a0d575",
        "4bdc822b82408a8b4bf03f728b9718020404404044a4a7bb5545045b2be3b32b",
        "df67528f80488382dcc50b502cbd2ceec31399c5e3cd7e2696d53953ca79dd0f",
        "40bd6b4b1448f8c580b46f711da775b1c50e2c0a7feb421686052b166349b846"),
    "HK-S": (
        "0fe85f9d82accea451b71ed734b2d46dcc0e9d0d1fcc4f2c02238ec646185880",
        "bd54a97a2cb37bb0ab666604886f6a3a6b71e8d2a057b038e657e0af742937c8",
        "4b2f2b5ddc4df7abc094ad531d8e05199db53dfd4fddef984d3e6275df0daa0a",
        "95837b4a85c996b86978bff2d14a62984227d8efcee77a27ae2a39678e8c4b0f"),
}
STAGES = ("T1", "T2", "CALL", "H3")


def shift(now, ms):
    return (datetime.fromisoformat(now) + timedelta(milliseconds=ms)).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")


def submission(route, req):
    sample = json.loads(req.raw)["snapshot"]
    request = oms.Request(route, req.intent_id, req.key, req.expires_at, req.raw)
    order = Order(req.intent_id, route, req.raw, sample["qty"], sample["lots"], sample["price_minor"])
    return Submission(req, request, order)


class Lab:
    def __init__(self, stock):
        self.stock, self.route = stock, stock.route
        now = stock.ctx.now
        raw = encode(dict(json.loads(stock.request.raw), snapshot_id="Q-" + self.route))
        req = replace(stock.request, raw=raw, quote_hash=sha256(raw).hexdigest(),
                      key="R-" + self.route, intent_id="I-" + self.route, expires_at=shift(now, 60000))
        stock.change(history=(raw,))
        stock.mandate(expires_at=req.expires_at)
        stock.position(cash_cents=100000 if self.route == "US-S" else 1000000)
        self.sub = submission(self.route, req)
        self.principal = "worker1"
        self.lease = Lease("worker1", 1, shift(now, 120000))
        self.source = Source("LOCAL_SIM", str(uuid4()), str(uuid4()))
        self.reads, self.views, self.rows = [], [], []
        self.overrides = {}
        self.fence = self.ticket = self.grant = self.attempt = None
        self.gate = StockIssuer(self.read, self.read_locked)

    def read(self, stage, route):
        self.reads.append(stage)
        role = {"T1": "RISK", "T2": "EXECUTOR", "CALL": "EXECUTOR", "H3": "LOCAL_SIM"}[stage]
        ctx = self.stock.ctx
        return replace(ctx, session=Session(ctx.session.boundary, self.principal, role, stage))

    def read_locked(self, stage, route, key, intent):
        self.views.append(stage)
        src = self.source
        terminal = Terminal(src.instance, src.generation, intent, (), (), (), ())
        view = Locked(SCOPE, True, True, self.stock.ctx.now, src,
                      tuple(i.digest() for i in self.rows if i.key == key),
                      tuple(i.digest() for i in self.rows if i.hold.intent_id == intent),
                      tuple((i.digest(), i.hold.reserved_cents) for i in self.rows),
                      self.fence, terminal, self.ticket, self.grant)
        return replace(view, **self.overrides)

    def run(self, stage):
        presented = {"T1": None, "T2": self.lease, "CALL": self.attempt, "H3": self.attempt}
        return self.gate.check(stage, self.route, self.sub, presented[stage])

    def advance(self, stage):
        result = self.run(stage)
        assert result.clearance, result.audit
        obs = result.clearance.observation
        original = oms.validate(self.sub.request, obs)
        a, ref = obs.approval, self.sub.risk.intent_id
        assert digest(original) == result.issued.original_hash
        if stage == "T1":
            self.rows.append(result.issued)
            self.fence = Fence(SCOPE, a.issuer, digest(original),
                               (ref, ref, a.authorization_id, a.reservation_id), self.lease,
                               True, True, True, "READY", None, None, None, True)
        elif stage == "T2":
            # Model the winner's independent committed attempt, not a second approval.
            self.attempt = Attempt(str(uuid4()), digest(original), self.lease, obs.now)
            self.fence = replace(self.fence, state="ATTEMPTED", attempt=self.attempt,
                                 attempt_hash=digest(asdict(self.attempt)), unattempted=False,
                                 consumed_by=self.attempt.attempt_id)
            self.ticket = digest(dict(environment="SIMULATOR", account_id="A", route=self.route,
                                      intent_id=ref, ref=ref, authorization_id=a.authorization_id,
                                      reservation_id=a.reservation_id, binding_hash=digest(original),
                                      attempt=asdict(self.attempt), instance=self.source.instance,
                                      generation=a.generation))
        else:
            grant = result.clearance.grant
            grant.check(self.sub.order)
            result.clearance.review.check(grant)
            if stage == "CALL":
                self.grant = grant
            else:
                assert grant == self.grant
        return result

    def until(self, stage):
        for previous in STAGES[:STAGES.index(stage)]:
            self.advance(previous)

    def deny(self, stage, reason=None):
        before = self.gate.counts, self.gate.reservations, self.gate.issuances
        result = self.run(stage)
        assert result.clearance is result.issued is None
        assert result.audit.reserved_delta == 0
        assert before == (self.gate.counts, self.gate.reservations, self.gate.issuances)
        if reason:
            assert result.audit.primary == reason
        return result.audit.primary


@pytest.fixture
def lab(stock):
    return Lab(stock)


def test_three_deliveries_one_guard(lab):
    first = lab.advance("T1")
    i, a = first.issued, first.issued.approval
    assert (i.quote_hash, i.request_hash, a.intent_hash, i.order_hash) == EXPECTED[lab.route]
    assert (a.currency, a.amount_minor) == (("USD", 10000) if lab.route == "US-S" else ("HKD", 400000))
    assert len({a.authorization_id, a.reservation_id, a.decision_id, i.key}) == 4
    assert a.reservation_id == i.hold.reservation_id
    assert first.audit.reserved_delta == a.amount_minor
    for _ in range(2):
        replay = lab.run("T1")
        assert replay.audit.primary == "REPLAY" and replay.audit.reserved_delta == 0
        assert replay.issued == i and replay.clearance is None
    lab.advance("T2")
    lab.advance("CALL")
    assert lab.gate.counts == Counts(1, 1, 1, 0)
    lab.advance("H3")
    assert lab.reads == lab.views == ["T1"] * 3 + ["T2", "CALL", "H3"]
    assert lab.gate.counts == Counts(1, 1, 1, 1)
    print("RISK03", lab.route, json.dumps(asdict(i), sort_keys=True), lab.gate.counts)
    lab.deny("H3", "REPEATED_H3")
    assert lab.gate.before_call(lab.route, lab.sub.risk).primary == "ISSUER_REQUIRED"


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("age", [4999, 5000])
def test_quote_cutoff(lab, stage, age):
    lab.until(stage)
    now = shift(lab.stock.ctx.now, age)
    lab.stock.change(now=now)
    lab.stock.position(as_of=now)
    if age == 4999:
        assert lab.advance(stage).clearance.observation.now == now
    else:
        lab.deny(stage, "QUOTE_STALE")


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("field,value", [
    ("now", None), ("revoked", True), ("connected", False), ("healthy", False),
    ("kill_switch", True), ("strategy_enabled", False), ("risk_version", 2),
    ("portfolio", None), ("clock_skew_ms", 1), ("entitled", False), ("mandate", None),
])
def test_locked_denials_and_recovery(lab, stage, field, value):
    lab.until(stage)
    lab.stock.change(**{field: value})
    lab.deny(stage)
    for operation in ("CANCEL", "RECONCILE"):
        assert recovery_access(Session(lab.stock.ctx.session.boundary, "ops", "RECOVERY",
                                       operation), operation)


@pytest.mark.parametrize("stage", STAGES[1:])
@pytest.mark.parametrize("fault", ["instance", "generation", "account", "absent", "reservation",
                                   "terminal", "history", "lease", "owner", "work", "origin",
                                   "no_lock", "dirty", "funds", "expired", "clock"])
def test_recheck_independent_reads(lab, stage, fault):
    lab.until(stage)
    if fault in ("instance", "generation"):
        lab.source = replace(lab.source, **{fault: "replacement"})
    elif fault == "funds":
        lab.stock.position(cash_cents=0)
    elif fault in ("owner", "lease", "expired"):
        changes = {"lease": dict(epoch=2), "owner": dict(holder="worker2"),
                   "expired": dict(expires_at=lab.stock.ctx.now)}
        lab.fence = replace(lab.fence, lease=replace(lab.lease, **changes[fault]))
    elif fault in ("dirty", "work", "origin"):
        lab.fence = replace(lab.fence, **{"dirty": dict(terminal_empty=False), "work": dict(work=()),
                                         "origin": dict(original_hash="other")}[fault])
    else:
        lab.overrides = {"account": dict(scope=("SIMULATOR", "B")), "absent": dict(by_id=()),
                         "reservation": dict(reservations=()), "terminal": dict(terminal=None),
                         "history": dict(history_verified=False), "no_lock": dict(locked=False),
                         "clock": dict(now=shift(lab.stock.ctx.now, -1))}[fault]
    lab.deny(stage)
    assert lab.reads[-1] == lab.views[-1] == stage


@pytest.mark.parametrize("stage", ["CALL", "H3"])
@pytest.mark.parametrize("fault", ["attempt", "consumer", "digest", "ticket", "unattempted"])
def test_committed_attempt(lab, stage, fault):
    lab.until(stage)
    if fault == "ticket":
        lab.ticket = "other"
    else:
        lab.fence = replace(lab.fence, **{
            "attempt": dict(attempt=None), "consumer": dict(consumed_by="other"),
            "digest": dict(attempt_hash="wrong"), "unattempted": dict(unattempted=True)}[fault])
    lab.deny(stage)


def test_guard_cannot_reuse_failed_grant(lab):
    lab.until("H3")
    saved = lab.grant
    lab.grant = replace(saved, authorization_id="plan")
    lab.deny("H3", "GRANT_INVALID")
    lab.grant = saved
    lab.deny("H3", "FENCED")


@pytest.mark.parametrize("fault", ["key", "intent_id", "request", "order", "raw"])
def test_conflict(lab, fault):
    lab.advance("T1")
    if fault == "request":
        lab.sub = replace(lab.sub, request=replace(lab.sub.request, expires_at=lab.stock.ctx.now))
    elif fault == "order":
        lab.sub = replace(lab.sub, order=replace(lab.sub.order, qty=1))
    else:
        value = lab.sub.risk.raw + b" " if fault == "raw" else "different"
        lab.sub = submission(lab.route, replace(lab.sub.risk, **{fault: value}))
    lab.deny("T1", "INTENT_CONFLICT")


def test_orphan_freezes_both_keys(lab):
    assert lab.run("T1").audit.primary == "SIM_ISSUED"
    lab.deny("T1", "COMMIT_UNKNOWN")
    lab.sub = submission(lab.route, replace(lab.sub.risk, key="new", intent_id="new"))
    lab.deny("T1", "COMMIT_UNKNOWN")


@pytest.mark.parametrize("fault", ["revoked", "kill_switch", "now", "clock_skew_ms"])
def test_cross_route_stop(lab, option, fault):
    lab.until("H3")
    saved = lab.stock
    lab.stock = option
    option.change(**{fault: None if fault in ("now", "clock_skew_ms") else True})
    before = lab.gate.counts
    for _ in range(3):
        result = lab.gate.check("T1", option.route, Submission(option.request, None, None))
        assert result.clearance is result.issued is None and result.audit.reserved_delta == 0
        assert lab.gate.counts == before
    lab.stock = saved
    lab.deny("H3", "POLICY_MISMATCH")
    lab.sub = submission(lab.route, replace(lab.sub.risk, key="new", intent_id="new"))
    lab.deny("T1", "POLICY_MISMATCH")


@pytest.mark.parametrize("stage", STAGES)
def test_options_never_reach_ledger(option, stage):
    def read(stage, route):
        role = {"T1": "RISK", "T2": "EXECUTOR", "CALL": "EXECUTOR", "H3": "LOCAL_SIM"}[stage]
        return replace(option.ctx, session=Session(option.ctx.session.boundary, "worker1", role, stage))

    gate = StockIssuer(read, lambda *_: pytest.fail("option touched ledger"))
    for _ in range(3):
        result = gate.check(stage, option.route, Submission(option.request, None, None))
        assert result.audit.primary == "OPTIONS_DISABLED"
        assert gate.counts == Counts(0, 0, 0, 0) and gate.issuances == gate.reservations == ()


def test_high_limit_and_off_tick(lab):
    price = lab.sub.order.price_minor
    lab.stock.mandate(limits=replace(lab.stock.ctx.mandate.limits,
                                    order_cents=price * lab.sub.order.qty))
    sample = json.loads(lab.sub.risk.raw)
    for diff in (lab.stock.ctx.mandate.tick_cents, 1):
        sample["snapshot"]["price_minor"] = price + diff
        lab.sub = submission(lab.route, replace(lab.sub.risk, raw=encode(sample)))
        lab.deny("T1", "TICK_INVALID" if lab.route == "HK-S" and diff == 1 else "LIMIT_EXCEEDED")


def test_competing_claims(lab):
    lab.advance("T1")
    ready = Barrier(2)

    def claim(_):
        ready.wait(timeout=5)
        return lab.run("T2").audit.primary

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(claim, range(2))) == ["ALREADY_CLAIMED", "SIM_RECHECKED"]
    assert lab.gate.counts == Counts(1, 1, 0, 0)


def test_account_budget(lab):
    cost = lab.sub.order.qty * lab.sub.order.price_minor
    lab.stock.position(cash_cents=cost * 3 // 2)
    ready, lock = Barrier(2), Lock()

    def intake(index):
        sub = submission(lab.route, replace(lab.sub.risk, intent_id=f"I{index}", key=f"K{index}"))
        ready.wait(timeout=5)
        with lock:  # account lock held through publication
            result = lab.gate.check("T1", lab.route, sub)
            if result.issued:
                lab.rows.append(result.issued)
            return result.audit.primary

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(intake, range(2))) == ["LIMIT_EXCEEDED", "SIM_ISSUED"]
    assert lab.gate.counts == Counts(1, 1, 0, 0)
    assert sum(h.reserved_cents for h in lab.gate.reservations) == cost


def test_same_account_independent_market_clocks(scenario):
    us, hk = Lab(scenario("US-S")), Lab(scenario("HK-S"))
    routes = {us.route: us, hk.route: hk}
    gate = StockIssuer(lambda stage, route: routes[route].read(stage, route),
                       lambda stage, route, *keys: routes[route].read_locked(stage, route, *keys))
    hk.rows = us.rows
    for lab in (us, hk):
        lab.gate = gate
        lab.advance("T1")
    for lab in (hk, us):
        for stage in STAGES[1:]:
            lab.advance(stage)
    assert gate.counts == Counts(2, 2, 2, 2)
    assert {h.currency: h.reserved_cents for h in gate.reservations} == {"USD": 10000, "HKD": 400000}


@pytest.mark.parametrize("fault", ["now", "clock_skew_ms"])
def test_missing_version_and_clock(lab, option, fault):
    lab.until("H3")
    stock = lab.stock
    option.change(risk_version=None, **{fault: None})
    lab.stock = option
    result = lab.gate.check("T1", option.route, Submission(option.request, None, None))
    assert result.audit.primary == "CLOCK_UNTRUSTED"
    lab.stock = stock
    lab.deny("H3", "POLICY_MISMATCH")


@pytest.mark.parametrize("stage", ["CALL", "H3"])
def test_lease_change_fences_original_even_after_restore(lab, stage):
    lab.until(stage)
    saved = lab.fence
    lab.fence = replace(saved, lease=replace(lab.lease, epoch=2))
    lab.deny(stage, "ATTEMPT_MISMATCH")
    lab.fence = saved
    lab.deny(stage, "FENCED")


def test_duplicate_claim_cannot_fence_original(lab):
    lab.until("CALL")
    saved = lab.fence
    lab.fence = replace(saved, state="READY", unattempted=True, consumed_by=None,
                        attempt=None, attempt_hash=None)
    ticket, lab.ticket = lab.ticket, None
    lab.deny("T2", "ALREADY_CLAIMED")
    lab.fence, lab.ticket = saved, ticket
    lab.advance("CALL")
    lab.advance("H3")
    assert lab.gate.counts == Counts(1, 1, 1, 1)


@pytest.mark.parametrize("stage", STAGES[1:])
def test_changed_limit_at_dispatch(lab, stage):
    lab.until(stage)
    doc = json.loads(lab.sub.risk.raw)
    doc["snapshot"]["price_minor"] += lab.stock.ctx.mandate.tick_cents
    lab.sub = submission(lab.route, replace(lab.sub.risk, raw=encode(doc)))
    lab.deny(stage, "INTENT_CONFLICT")


def test_guard_needs_prior_call(lab):
    lab.until("CALL")
    lab.deny("H3")
    assert lab.gate.counts == Counts(1, 1, 0, 0)


@pytest.mark.parametrize("stage", STAGES)
def test_window_end_exclusive(lab, stage):
    start = lab.stock.ctx.now
    end = shift(start, 1)
    lab.stock.mandate(expires_at=end)
    lab.until(stage)
    lab.stock.change(now=end)
    lab.deny(stage, "AUTH_EXPIRED")


def install_successor(lab):
    lab.advance("T1")
    current = replace(lab.lease, epoch=2, holder="worker2")
    lab.fence = replace(lab.fence, lease=current)
    return current


@pytest.mark.parametrize("arrival", ["direct", "old_first", "old_expired"])
def test_ready_takeover(lab, arrival):
    current = install_successor(lab)
    holds = lab.gate.reservations
    assert [h.reserved_cents for h in holds] == [10000 if lab.route == "US-S" else 400000]
    if arrival != "direct":
        if arrival == "old_expired":
            lab.lease = replace(lab.lease, expires_at=lab.stock.ctx.now)
        lab.deny("T2", "LEASE_INVALID")
        assert lab.gate.audit[-1].stage == "T2"
        assert lab.gate.audit[-1].original_hash == lab.rows[0].request_hash
        assert lab.fence.state == "READY" and lab.fence.unattempted is True
        assert lab.fence.attempt is lab.fence.consumed_by is None
        assert lab.gate.counts == Counts(1, 1, 0, 0)

    lab.principal, lab.lease = current.holder, current
    lab.advance("T2")
    assert lab.fence.consumed_by == lab.attempt.attempt_id and lab.attempt.lease == current
    call = lab.advance("CALL")
    guard = lab.advance("H3")
    assert call.clearance.grant == guard.clearance.grant
    assert guard.clearance.grant.owner == current.holder
    assert lab.gate.counts == Counts(1, 1, 1, 1) and lab.gate.reservations == holds
    assert lab.reads == lab.views == ["T1"] + ["T2"] * (1 if arrival == "direct" else 2) + ["CALL", "H3"]
    lab.deny("T2", "ALREADY_CLAIMED")
    lab.deny("H3", "REPEATED_H3")


@pytest.mark.parametrize("fault", [
    "same_epoch", "future_epoch", "zero_epoch", "bool_epoch", "wrong_owner", "bad_expiry",
    "current_expired", "current_epoch", "current_holder", "attempt", "attempt_hash",
    "consumed_by", "unattempted", "state", "work", "origin", "terminal_empty", "terminal",
    "ticket_hash", "grant", "locked", "history_verified", "reservations", "source",
])
def test_ambiguous_first_t2_still_fences(lab, fault):
    current = install_successor(lab)
    ready = lab.fence
    old = lab.lease
    presented_fields = {
        "same_epoch": dict(epoch=2), "future_epoch": dict(epoch=3), "zero_epoch": dict(epoch=0),
        "bool_epoch": dict(epoch=True), "wrong_owner": dict(holder="worker3"),
        "bad_expiry": dict(expires_at=None),
    }
    current_fields = {
        "current_expired": dict(expires_at=lab.stock.ctx.now),
        "current_epoch": dict(epoch=True), "current_holder": dict(holder=""),
    }
    fence_fields = {
        "attempt": Attempt("prior", ready.original_hash, lab.lease, lab.stock.ctx.now),
        "attempt_hash": "prior", "consumed_by": "prior", "unattempted": False,
        "state": "ATTEMPTED", "work": (), "origin": "wrong", "terminal_empty": False,
    }
    if fault in presented_fields:
        lab.lease = replace(lab.lease, **presented_fields[fault])
    elif fault in current_fields:
        lab.fence = replace(ready, lease=replace(current, **current_fields[fault]))
    elif fault in fence_fields:
        field = "original_hash" if fault == "origin" else fault
        lab.fence = replace(ready, **{field: fence_fields[fault]})
    else:
        values = dict(terminal=None, ticket_hash="prior", grant="prior", locked=False,
                      history_verified=False, reservations=(), source=None)
        lab.overrides = {fault: values[fault]}
    lab.deny("T2")
    lab.fence, lab.overrides = ready, {}
    lab.lease = old
    assert lab.deny("T2") in ("FENCED", "COMMIT_UNKNOWN")
    lab.principal, lab.lease = current.holder, current
    assert lab.deny("T2") in ("FENCED", "COMMIT_UNKNOWN")
    assert lab.gate.counts == Counts(1, 1, 0, 0)


@pytest.mark.parametrize("fault", ["revoked", "clock", "commit", "funds"])
def test_successor_must_reread_after_stale(lab, fault):
    current = install_successor(lab)
    lab.deny("T2", "LEASE_INVALID")
    lab.principal, lab.lease = current.holder, current
    original = lab.stock.ctx
    if fault == "revoked":
        lab.stock.change(revoked=True)
    elif fault == "clock":
        lab.stock.change(now=None)
    elif fault == "commit":
        lab.overrides = dict(by_id=())
    else:
        lab.stock.position(cash_cents=0)
    lab.deny("T2", {"revoked": "AUTH_EXPIRED", "clock": "CLOCK_UNTRUSTED",
                    "commit": "COMMIT_UNKNOWN", "funds": "LIMIT_EXCEEDED"}[fault])
    lab.stock.ctx, lab.overrides = original, {}
    assert lab.deny("T2") in ("POLICY_MISMATCH", "COMMIT_UNKNOWN", "FENCED")
