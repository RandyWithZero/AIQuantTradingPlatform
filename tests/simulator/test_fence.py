from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
from threading import Barrier

import pytest

from backend.core.contracts import digest
from backend.simulator.gateway import Gateway


@pytest.mark.parametrize("field,value", [
    ("environment", "PAPER"), ("environment", "LIVE"), ("account", "B"),
    ("source", "external"), ("adapter", "sdk"), ("live_enabled", 0), ("live_enabled", True),
    ("allow_options", True), ("instrument_id", "SYNTH-CALL"), ("venue", None),
    ("currency", "HKD"), ("tick_cents", True), ("tick_cents", 0),
])
def test_config(inputs, field, value):
    inputs["config"] = replace(inputs["config"], **{field: value})
    with pytest.raises(ValueError, match="CONFIG_UNSAFE"):
        Gateway(**inputs)


@pytest.mark.parametrize("field,value", [
    ("grant_digest", None), ("attempt_digest", "changed"), ("generation", "journal-2"),
    ("signal", None), ("intent", None), ("decision", None),
])
def test_original_evidence(inputs, field, value):
    inputs["origin"] = replace(inputs["origin"], **{field: value})
    with pytest.raises(ValueError):
        Gateway(**inputs)


@pytest.mark.parametrize("old,new", [
    (b'"A"', b'"B"'), (b'"STOCK"', b'"OPTION"'), (b'"USD"', b'"HKD"'),
    (b'"10.00"', b'"10.01"'), (b'"10"', b'"1.0"'), (b'"DAY"', b'"GTC"'),
    (b'"BUY"', b'"SELL"'), (b'"LIMIT"', b'"MARKET"'), (b'"SHARE"', b'"CONTRACT"'),
    (b'"qty":', b'"qty":"10","qty":'),
])
def test_intent_wire(inputs, old, new):
    origin = inputs["origin"]
    inputs["origin"] = replace(origin, intent=origin.intent.replace(old, new))
    with pytest.raises(ValueError):
        Gateway(**inputs)


@pytest.mark.parametrize("field,value", [
    ("attempts", None), ("attempts", ()), ("orders", None), ("mapped", None),
    ("orders", ("other",)), ("mapped", ("other",)), ("generation", "old"),
    ("history_verified", 1), ("consumed_by", "other"), ("issued", None),
    ("reserved_usd", "99.99"), ("reservation_id", None), ("pending", None), ("outbox", ()),
])
def test_h3_and_seal_require_readable_local_history(inputs, gateway, ticket, field, value):
    gateway.preflight("worker1", ticket)
    gateway.refresh("venue", replace(inputs["local"], **{field: value}), inputs["review"])
    with pytest.raises(ValueError):
        gateway.seal("recover", ticket)
    with pytest.raises(ValueError):
        gateway.submit("worker1", ticket)
    assert gateway.lookup("oms", ticket.ref) is None
    assert gateway.query("oms", ticket.ref, 0) is None
    assert gateway.counters("oms")["S"] == 0


@pytest.mark.parametrize("changes", [
    dict(epoch=2, owner="worker2"), dict(owner="worker2"), dict(epoch=True),
    dict(lease_end=90001), dict(risk_version=2), dict(policy_hash="wrong"),
    dict(reviewed_attempt=None), dict(healthy=1), dict(entitled=False), dict(delayed=True),
    dict(revoked=True), dict(connected=False), dict(stopped=True), dict(frozen=0),
    dict(unknown_since=0), dict(limits_ok=None), dict(clock_skew=False),
    dict(quote_at=-5000), dict(positions_at=-5000), dict(quote_at=1),
    dict(positions_at=1), dict(now=60000, quote_at=60000, positions_at=60000),
])
def test_s25_change_after_preflight_blocks_h3(inputs, gateway, ticket, changes):
    gateway.preflight("worker1", ticket)
    gateway.refresh("venue", inputs["local"], replace(inputs["review"], **changes))
    with pytest.raises((ValueError, ConnectionError)):
        gateway.submit("worker1", ticket)
    assert gateway.counters("oms")["C"] == 1
    assert gateway.counters("oms")["S"] == 0
    assert gateway.seal("recover", ticket).state == "SEALED_UNACCEPTED"


def test_s25_expiry_before_call_and_no_epoch_rollback(inputs, gateway, ticket):
    gateway.refresh("venue", inputs["local"], replace(inputs["review"], epoch=2))
    with pytest.raises(ValueError, match="FENCE_REGRESSED"):
        gateway.refresh("venue", inputs["local"], inputs["review"])
    with pytest.raises(ValueError, match="FENCED"):
        gateway.preflight("worker1", ticket)
    assert gateway.counters("oms") == dict(C=0, S=0, calls=())


def test_revocation_cannot_be_undone_by_restoring_inputs(inputs, gateway, ticket):
    gateway.refresh("venue", inputs["local"], replace(inputs["review"], revoked=True))
    gateway.refresh("venue", inputs["local"], inputs["review"])
    with pytest.raises(ValueError, match="FENCED"):
        gateway.submit("worker1", ticket)


@pytest.mark.parametrize("session", ["other", "unknown"])
def test_no_cross_domain_access(session, gateway, ticket):
    for fn, args in [(gateway.submit, (ticket,)), (gateway.seal, (ticket,)),
                     (gateway.cancel, (ticket.ref,)), (gateway.query, (ticket.ref, 0)),
                     (gateway.replay, (ticket.ref,)), (gateway.counters, ()),
                     (gateway.lookup, ("invalid",)), (gateway.refresh, (None, None))]:
        with pytest.raises(PermissionError, match="FORBIDDEN"):
            fn(session, *args)
    assert gateway.counters("oms")["S"] == 0


@pytest.mark.parametrize("field,value", [
    ("epoch", True), ("order_hash", "other"), ("ref", "J"), ("attempt_id", "other"),
    ("key", "other"), ("decision_id", "other"), ("reservation_id", "other"),
])
def test_conflicts_do_not_overwrite(opened, ticket, field, value):
    old = opened.lookup("oms", ticket.ref)
    with pytest.raises(ValueError, match="INTENT_CONFLICT"):
        opened.submit("worker1", replace(ticket, **{field: value}))
    assert opened.lookup("oms", ticket.ref) == old
    assert opened.counters("oms")["S"] == 1


def test_h3_race(gateway, ticket):
    start = Barrier(3, timeout=5)

    def enter(fn, session):
        start.wait()
        try:
            return fn(session, ticket).state
        except ValueError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = [pool.submit(enter, gateway.submit, "worker1") for _ in range(2)]
        futures.append(pool.submit(enter, gateway.seal, "recover"))
        results = [f.result() for f in futures]
    stats = gateway.counters("oms")
    assert stats["C"] == 2
    if stats["S"] == 1:
        assert results == ["ACCEPTED", "ACCEPTED", "ALREADY_ACCEPTED"]
    else:
        assert results == ["SEALED_UNACCEPTED"] * 3
        assert stats["S"] == 0


def test_other_worker_cannot_present_original_ticket(gateway, ticket):
    with pytest.raises(PermissionError):
        gateway.submit("worker2", ticket)
    assert gateway.counters("oms")["S"] == 0


@pytest.mark.parametrize("now", [1499, 1500, 1501])
def test_s25_lease_expiry_independent_of_grant(inputs, ticket, now):
    t = replace(ticket, lease_end=1500)
    fingerprint = digest(asdict(t))
    inputs["origin"] = replace(inputs["origin"], attempt=t, attempt_digest=fingerprint)
    inputs["local"] = replace(inputs["local"], attempts=(t,))
    inputs["review"] = replace(inputs["review"], now=now, lease_end=1500, reviewed_attempt=fingerprint)
    gateway = Gateway(**inputs)
    if now < 1500:
        assert gateway.submit("worker1", t).state == "ACCEPTED"
    else:
        with pytest.raises(ValueError, match="FENCED"):
            gateway.submit("worker1", t)
        assert gateway.counters("oms")["S"] == 0


def test_signal_target_must_equal_delta_from_zero(inputs):
    o = inputs["origin"]
    inputs["origin"] = replace(o, signal=o.signal.replace(b'"target_qty": "10"', b'"target_qty": "11"'))
    with pytest.raises(ValueError, match="REFERENCE_MISMATCH"):
        Gateway(**inputs)


def test_s25_only_new_holder_has_t2(inputs, ticket, fill):
    # Different experiment: turnover happened BEFORE T2.
    new = replace(ticket, owner="worker2", epoch=2, attempt_id="attempt2")
    fp = digest(asdict(new))
    inputs["origin"] = replace(inputs["origin"], attempt=new, attempt_digest=fp)
    inputs["local"] = replace(inputs["local"], attempts=(new,), consumed_by="attempt2")
    inputs["review"] = replace(inputs["review"], owner="worker2", epoch=2, reviewed_attempt=fp)
    g = Gateway(**inputs)
    with pytest.raises(PermissionError):
        g.preflight("worker1", ticket)
    g.preflight("worker2", new)
    assert g.submit("worker2", new).state == "ACCEPTED"
    fill(g, "E1")
    assert g.counters("oms") == dict(C=1, S=1, calls=("ACCEPTED",))


def test_missing_review_cannot_reset_epoch(inputs, gateway):
    gateway.refresh("venue", inputs["local"], replace(inputs["review"], epoch=2))
    gateway.refresh("venue", inputs["local"], None)
    with pytest.raises(ValueError, match="FENCE_REGRESSED"):
        gateway.refresh("venue", inputs["local"], inputs["review"])


def test_missing_outcome_with_residual_position_never_seals(opened, ticket):
    # Simulate a partial read. Recovery must not overwrite position 7.
    opened._journal = replace(opened._journal, outcome=None)
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        opened.seal("recover", ticket)
    assert opened._journal.records[6]["content"]["state"] == "ACCEPTED"


def test_local_mapping_present_before_h3(inputs, gateway, ticket):
    observed = replace(inputs["local"], orders=(ticket.ref,), mapped=(ticket.ref,))
    gateway.refresh("venue", observed, inputs["review"])
    with pytest.raises(ValueError, match="CONTEXT_MISMATCH"):
        gateway.seal("recover", ticket)
    gateway.refresh("venue", inputs["local"], inputs["review"])
    with pytest.raises(ValueError, match="FENCED"):
        gateway.submit("worker1", ticket)
    assert gateway.counters("oms")["S"] == 0
