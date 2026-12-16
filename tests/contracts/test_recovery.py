"""Synthetic callback, independent journal, and replay evidence. No database."""
from copy import deepcopy
from dataclasses import asdict
from decimal import Decimal

import pytest

from journal_fixture import journal_fixture
from recovery import Source, reconcile
from simulator import CHAIN, Model, ORDER, REF, economics, scenario
from test_vectors import read

P1, P2 = CHAIN[-2:]
X2 = "fill-5-other"


def event(e, m, execution=X2, **changes):
    def uid(n):
        return f"00000000-0000-4000-8000-{n:012d}"
    return dict(P1, event_id=uid(e), payload=dict(
        P1["payload"], report_id=uid(m), execution_id=execution, **changes))


COLLISION = event(6, 25)
LATE = event(7, 27, source_sequence="1")
ROGUE = event(9, 27, "fill-rogue", qty_delta="2", source_sequence="9")


def start(qty="10", limit="10.00", *, sealed=False, ack=True):
    b = Model(scenario(qty, limit))
    assert b.receive(b.intent["payload"]) == "NEW"
    assert b.claim_attempt(REF, 1)
    if sealed:
        assert b.seal(b.attempt, authorized=True)
    else:
        assert b.dispatch(b.attempt) == "RECORDED"
        if ack:
            b.mapped.update(b.orders)
    return b


def state(b):
    return b.cash, b.shares, b.reserved, len(b.fills)


def source(b, count=2):
    absent = b.outcome[0] == "SEALED_UNACCEPTED"
    assert not absent or not count
    rows = [dict(match=f"match{i}", position=i, order="O1", binding=asdict(b.attempt),
                 economics=economics(p["payload"]))
            for i, p in zip((8, 11), [P1, COLLISION][:count])]
    totals = dict(qty=count*4, leaves=0 if absent else 10-count*4,
                  cash=["1000.00", "960.00", "920.00"][count], unsettled="0.00")
    return journal_fixture(Source(tuple(range(1, 14)), b.outcome_at, 13, 13, b.revision,
                                  b.outcome, rows, totals, "ABSENT" if absent else "OPEN"))


def disputed():
    b = start()
    assert b.fill(P1) == "BOOKED"
    for e in (COLLISION, COLLISION, LATE):
        assert b.fill(e) == "QUARANTINE"
        assert state(b) == (960, 4, 60, 1)
    assert len(b.events) == len(b.messages) == 1 and b.frozen
    return b


@pytest.mark.parametrize("bad", [
    P1["payload"], dict(P1, causation_id=read("examples/denied")["event_id"]),
    dict(P1, environment="PAPER"), dict(P1, account_id="B"), dict(P1, schema_version="1.1.0"),
    event(5, 25, "fill-5", intent_id=CHAIN[0]["payload"]["signal_id"]),
    event(5, 25, "fill-5", client_order_ref=CHAIN[0]["payload"]["signal_id"]),
    event(5, 25, "fill-5", source="foreign"),
])
def test_bad_binding_leaves_all_effective_keys_free(bad):
    b = start()
    assert b.fill(bad) == "QUARANTINE"
    assert state(b) == (1000, 0, 100, 0) and not b.events and not b.messages
    assert [b.fill(P1), b.fill(P1)] == ["BOOKED", "DUPLICATE"]
    assert state(b) == (960, 4, 60, 1)


def test_event_and_status_message_identity_precede_execution():
    b = start()
    assert b.fill(CHAIN[3]) == "STATUS"
    assert b.fill(event(7, 24)) == "QUARANTINE"
    assert b.fill(P1) == "QUARANTINE"  # The order now has an unresolved conflict.
    assert state(b) == (1000, 0, 100, 0)
    b = start()
    assert b.fill(P1) == "BOOKED"
    assert b.fill(dict(P2, event_id=P1["event_id"])) == "QUARANTINE"
    assert state(b) == (960, 4, 60, 1)


@pytest.mark.parametrize("qty,limit,size,price,expected", [
    ("3", "10.00", "4", "10.00", (1000, 0, 30, 0)),
    ("10", "9.00", "4", "10.00", (1000, 0, 90, 0)),
    ("10", "9.00", "4", "9.00", (964, 4, 54, 1)),
    ("10", "9.00", "10", "9.00", (910, 10, 0, 1)),
    ("11", "10.00", "11", "10.00", (890, 11, 0, 1)),
    ("10", "9.00", "4", "8.75", (965, 4, 54, 1)),
])
def test_bound_order(qty, limit, size, price, expected):
    b = start(qty, limit)
    report = event(5, 25, "fill-5", qty_delta=size, price=price)
    assert b.fill(report) == ("BOOKED" if expected[-1] else "QUARANTINE")
    assert state(b) == expected
    if expected[-1]:
        assert b.fill(report) == "DUPLICATE"
        if b.shares == 4:
            assert b.fill(event(6, 26, qty_delta="6", price="9.00")) == "BOOKED"
            assert state(b) == (expected[0] - 54, 10, 0, 2)


def test_cumulative_and_preexisting_reserve_error():
    b = start("7")
    assert b.fill(P1) == "BOOKED"
    assert b.fill(event(6, 26)) == "QUARANTINE"
    assert state(b) == (960, 4, 30, 1)
    b.reserved = Decimal("29.00")
    assert b.fill(event(8, 28, "last", qty_delta="3")) == "QUARANTINE"
    assert state(b) == (960, 4, 29, 1)


def test_only_first_confirmed_at_cut():
    b = disputed()
    one = source(b, 1)
    assert reconcile(b, one, one.packet()) == "MATCHED"
    assert state(b) == (960, 4, 60, 1) and b.frozen
    assert b.fill(LATE) == "QUARANTINE"
    assert b.fill(event(8, 28, "unrelated")) == "QUARANTINE"
    assert state(b) == (960, 4, 60, 1)


def test_independent_proof_then_replay_and_immutable_alias():
    b = disputed()
    two = source(b)
    packet = two.packet()
    for _ in range(3):
        assert reconcile(b, two, packet) == "MATCHED"
        assert state(b) == (920, 8, 20, 2)
        assert len(b.events) == len(b.messages) == 1
    for _ in range(2):
        assert b.fill(LATE) == "DUPLICATE"
    assert b.fill(COLLISION) == b.fill(ROGUE) == "QUARANTINE"
    assert b.fill(event(8, 28, price="9.99")) == "EXECUTION_CONFLICT"
    assert state(b) == (920, 8, 20, 2)
    assert [p["execution_id"] for p in b.messages.values()] == ["fill-5", X2]


@pytest.mark.parametrize("first", ["callback", "snapshot"])
@pytest.mark.parametrize("abort", [True, False])
def test_h5_h6_callback_and_snapshot_share_x(first, abort):
    b = start()
    b.fill(P1)
    src = source(b)
    packet = src.packet()

    def run(path, fail):
        if path == "callback":
            return b.fill(LATE, abort=fail)
        return reconcile(b, src, packet, abort=fail)

    if abort:
        with pytest.raises(RuntimeError, match="H5"):
            run(first, True)
        assert state(b) == (960, 4, 60, 1)
        if first == "callback":
            assert run("snapshot", False) == "HOLD"
    else:
        run(first, False)
        assert state(b) == (920, 8, 20, 2)
    b = deepcopy(b)
    run(first, False)
    assert run("snapshot", False) == "MATCHED"
    assert run("callback", False) == "DUPLICATE"
    assert state(b) == (920, 8, 20, 2)


@pytest.mark.parametrize("abort", [True, False])
def test_earliest_pending_alias_has_priority(abort):
    b = start()
    first = event(5, 25, "fill-5", source_sequence="5")
    collision = event(6, 25, source_sequence="5")
    late = event(7, 27, source_sequence="4")
    assert b.fill(first) == "BOOKED"
    assert b.fill(collision) == "QUARANTINE"
    src = source(b)
    packet = src.packet()
    packet[1].remove(next(p for p in packet[1] if p["stream"] == "fills" and p["index"] == 1))
    assert reconcile(b, src, packet) == "HOLD" and state(b) == (960, 4, 60, 1)
    for _ in range(3):
        assert reconcile(b, src, src.packet()) == "MATCHED"
        assert state(b) == (920, 8, 20, 2)
    if abort:
        with pytest.raises(RuntimeError, match="H5"):
            b.fill(late, abort=True)
        assert b.inbox == [late] and len(b.messages) == 1
        assert reconcile(b, src, src.packet()) == "HOLD"
    else:
        assert b.fill(late) == "DUPLICATE"
    b = deepcopy(b)
    assert b.fill(ROGUE) == "QUARANTINE"
    assert [a[1] for a in b.audit[-2:]] == ["DUPLICATE", "QUARANTINE"]
    assert not b.inbox and len(b.messages) == 2 and state(b) == (920, 8, 20, 2)


    for report in (late, late, ROGUE, collision, None, ROGUE):
        if report is None:
            assert reconcile(b, src, src.packet()) == "HOLD"
            b = deepcopy(b)
        else:
            assert b.fill(report) == ("DUPLICATE" if report == late else "QUARANTINE")
        assert b.frozen and b.calls == len(b.orders) == 1
        assert state(b) == (920, 8, 20, 2)
        assert set(b.events) == {first["event_id"], late["event_id"]}
        assert [m["execution_id"] for m in b.messages.values()] == ["fill-5", X2]
        assert tuple(map(sum, zip(*b.batches.values()))) == (80, -80)


@pytest.mark.parametrize("count", [0, 1, 2])
def test_lost_ack_and_known_late_execution_survive_revocation(count):
    b = start(ack=False)
    b.revoked = True
    # The zero-fill history has no callback until after the confirmed empty cut.
    if count:
        assert b.fill(P1) == "QUARANTINE"
    src = source(b, count)
    assert reconcile(b, src, src.packet()) == "MATCHED"
    assert b.mapped == {REF}
    assert b.fill(P1) == ("DUPLICATE" if count else "BOOKED")
    assert b.calls == len(b.orders) == 1


def test_no_automatic_release_or_resend():
    b = Model()
    b.receive(ORDER)
    assert b.claim_attempt(REF, 1)
    assert reconcile(b, None, None) == "HOLD"
    for age in (29999, 30000, 31000):
        b = deepcopy(b)
        b.now = age
        assert b.unknown() == ("UNKNOWN" if age < 30000 else "NEEDS_REVIEW")
        assert b.receive(ORDER) == "REPLAY" and not b.claim_attempt(REF, 1)
        assert b.dispatch(b.attempt) == "NO_DISPATCH"
        assert b.reserved == 100 and not b.calls and not b.releases


@pytest.mark.parametrize("terminal,count", [("ABSENT", 0), ("REJECTED", 0), ("CANCELLED", 1)])
def test_proven_terminal_release_once(terminal, count):
    b = start(sealed=terminal == "ABSENT")
    src = source(b, count)
    src.status = terminal
    journal_fixture(src)
    for _ in range(3):
        assert reconcile(b, src, src.packet()) == "MATCHED"
        assert b.reserved == 0 and len(b.releases) == 1
        assert len(b.orders) == int(terminal != "ABSENT")
    assert sum(a[0] == "RELEASE" for a in b.audit) == 1
    if count:
        assert b.fill(P1) == "DUPLICATE"
        assert b.fill(P2) == "QUARANTINE"
        assert state(b) == (960, 4, 0, 1)


@pytest.mark.parametrize("sealed", [True, False])
@pytest.mark.parametrize("fault", [
    "gap", "late", "generation", "old-barrier", "behind", "regression", "revision",
    "pending", "missing", "extra", "mixed", "order", "cursor", "early-end", "digest",
    "count", "empty-stream", "scope", "only-total", "correction", "balance", "position",
    "leaves", "unsettled", "reserve", "outcome", "binding",
])
def test_no_partial_application_of_bad_proof(sealed, fault):
    b = start(sealed=True) if sealed else disputed()
    src = source(b, 0 if sealed else 2)
    if fault == "gap":
        src.committed = tuple(range(2, 14))
    elif fault == "late":
        src.committed = (*range(2, 14), 1)
    elif fault == "generation":
        src.generation = "other"
    elif fault == "old-barrier":
        src.barrier = src.outcome_at
    elif fault == "behind":
        src.barrier = 14
    elif fault == "regression":
        b.watermark = 14
    elif fault == "revision":
        b.revision += 1
    elif fault == "pending":
        b.inbox.append(P1)
    elif fault == "correction":
        src.corrections = ("pending",)
    elif fault == "balance":
        src.totals["cash"] = "1.00"
    elif fault == "position":
        src.totals["qty"] += 1
    elif fault == "leaves":
        src.totals["leaves"] += 1
    elif fault == "unsettled":
        src.totals["unsettled"] = "0.01"
    elif fault == "reserve":
        b.reserved -= 1
    elif fault == "outcome":
        src.outcome = ("ACCEPTED" if sealed else "SEALED_UNACCEPTED", b.attempt)
    elif fault == "binding":
        b.consumed_by = "other"
    packet = src.packet()
    manifest, pages = packet
    if fault == "missing":
        pages.pop(2)
    elif fault == "extra":
        pages.append(pages[-1])
    elif fault == "mixed":
        pages[-1]["generation"] = "journal-2"
    elif fault == "order":
        pages.reverse()
    elif fault == "cursor":
        pages[0]["next"] = 0
    elif fault == "early-end":
        pages[0]["next"] = 1
    elif fault == "digest":
        manifest["hashes"][0] = "bad"
    elif fault == "count":
        manifest["counts"]["fills"] = (7, 7)
    elif fault == "empty-stream":
        pages.remove(next(p for p in pages if p["stream"] == "corrections"))
    elif fault == "scope":
        manifest["scope"] = "other"
    elif fault == "only-total":
        pages.clear()
    before = state(b)
    assert reconcile(b, src, packet) == "HOLD"
    assert state(b) == before and not b.releases and b.frozen


@pytest.mark.parametrize("fault", ["match", "position", "price", "qty_delta", "execution_id",
                                    "fee", "binding", "order", "source", "missing", "first", "substitute"])
def test_independent_rows_must_prove_two_distinct_matches(fault):
    b = disputed()
    src = source(b)
    first, second = src.matches
    if fault in ("match", "position"):
        second[fault] = first[fault]
    elif fault in ("binding", "order"):
        second[fault] = "other"
    elif fault == "missing":
        src.matches.pop()
    elif fault == "substitute":
        second["economics"]["execution_id"] = "unrelated"
    elif fault == "first":
        first["economics"]["price"] = "9.99"
    else:
        second["economics"][fault] = dict(price="9.99", qty_delta="5", execution_id="fill-5",
                                           fee="1.00", source="other")[fault]
    journal_fixture(src)  # Recheck economics even with a matching upstream index.
    assert reconcile(b, src, src.packet()) == "HOLD"
    assert state(b) == (960, 4, 60, 1) and b.frozen


@pytest.mark.parametrize("branch", ["gap_timeout", "missing_page", "mixed_generation",
                                    "stale_check", "verified_prefix"])
def test_sealed_call_prefix(branch):
    b = start(sealed=True)
    assert b.gateway(REF, 1, b.attempt) == "SEALED_UNACCEPTED"
    src = source(b, 0)
    src.committed, src.barrier, src.watermark = (2, 3), 3, 0
    src.snapshot = "old"
    packet = src.packet()
    assert reconcile(b, src, packet) == "HOLD"
    assert b.receive(ORDER) == "REPLAY"
    assert b.receive(dict(ORDER, intent_id="J", idempotency_key="J")) == "ACCOUNT_FROZEN"
    if branch == "gap_timeout":
        b.now = 29999
        assert b.unknown() == "UNKNOWN"
        b = deepcopy(b)
        b.now += 1
        assert b.unknown() == "NEEDS_REVIEW"
        assert b.receive(ORDER) == "REPLAY" and not b.claim_attempt(REF, 1)
    else:
        fresh = deepcopy(src)
        fresh.committed, fresh.watermark, fresh.snapshot = (1, 2, 3), 3, "fresh"
        journal_fixture(fresh)
        assert reconcile(b, src, packet) == reconcile(b, fresh, packet) == "HOLD"
        packet = fresh.packet()
        assert not b.releases and b.reserved == 100
        if branch == "missing_page":
            packet[1].remove(next(p for p in packet[1] if p["stream"] == "fills"))
        elif branch == "mixed_generation":
            next(p for p in packet[1] if p["stream"] == "balances")["generation"] = "G2"
        elif branch == "stale_check":
            b.inbox.append(P1)
        if branch == "verified_prefix":
            for _ in range(2):
                for _ in range(2):
                    assert reconcile(b, fresh, packet) == "MATCHED"
                b = deepcopy(b)
        else:
            assert reconcile(b, fresh, packet) == "HOLD"
    released = int(branch == "verified_prefix")
    assert len(b.releases) == sum(a[0] == "RELEASE" for a in b.audit) == released
    assert state(b) == (1000, 0, 100 * (1 - released), 0)
    assert b.calls == 1 and not b.orders and b.frozen


def test_accepted_timeout_retains_original_order():
    b = start(ack=False)
    assert reconcile(b, None, None) == "HOLD"
    b.now = 30000
    assert b.unknown() == "NEEDS_REVIEW"
    assert b.receive(ORDER) == "REPLAY" and not b.claim_attempt(REF, 1)
    assert b.calls == len(b.orders) == 1 and b.reserved == 100
    assert not b.seal(b.attempt, authorized=True)


@pytest.mark.parametrize("fault", ["missing_batch", "unequal_entries", "reservation_row"])
def test_lock_time_accounting_must_still_match(fault):
    b = disputed()
    src = source(b)
    packet = src.packet()
    if fault == "missing_batch":
        b.batches.clear()
    elif fault == "unequal_entries":
        b.batches[("LOCAL_SIM", "fill-5")] = (40, -39)
    else:
        b.allocations.clear()
    assert reconcile(b, src, packet) == "HOLD"
    assert state(b) == (960, 4, 60, 1)


@pytest.mark.parametrize("message,conflict", [(25, "QUARANTINE"), (27, "EXECUTION_CONFLICT")])
def test_open_dispute_survives_alias_and_restart_until_complete_proof(message, conflict):
    b = start()
    assert b.fill(P1) == "BOOKED"
    bad = event(7, message, "fill-5", price="9.99", source_sequence="4")
    assert b.fill(bad) == conflict
    assert b.unresolved == {"fill-5"}
    b = deepcopy(b)
    assert b.fill(event(8, 28, "fill-5")) == "DUPLICATE"  # alias, no adjudication
    later = event(9, 29, "fill-rogue", qty_delta="2", source_sequence="9")
    assert b.fill(later) == "QUARANTINE"
    assert state(b) == (960, 4, 60, 1) and b.unresolved == {"fill-5"}
    assert len(b.events) == len(b.messages) == 2 and not b.releases
    src = source(b)
    src.matches[1]["economics"] = economics(later["payload"])
    src.totals.update(qty=6, leaves=4, cash="940.00")
    journal_fixture(src)
    incomplete = src.packet()
    incomplete[1].pop()
    assert reconcile(b, src, incomplete) == "HOLD"
    assert b.unresolved and b.awaiting and state(b) == (960, 4, 60, 1)
    for _ in range(3):
        b = deepcopy(b)
        assert reconcile(b, src, src.packet()) == "MATCHED"
        assert not b.unresolved and not b.awaiting
        assert state(b) == (940, 6, 40, 2) and len(b.batches) == 2
    assert b.fill(later) == "DUPLICATE"
    assert state(b) == (940, 6, 40, 2)


def test_clean_order_can_book_new_fill_directly():
    b = start()
    assert b.fill(P1) == "BOOKED"
    assert b.fill(event(9, 29, "fill-rogue", qty_delta="2", source_sequence="9")) == "BOOKED"
    assert state(b) == (940, 6, 40, 2)


@pytest.mark.parametrize("options_only", [True, False])
def test_unsupported_assignment_is_audited_once_per_delivery(options_only):
    b = Model(options_only=options_only)
    notice = dict(environment="SIMULATOR", account="A", event_id="qa-assignment-1",
                  option="SYNTH-CALL", assigned_contracts="1", claimed_total_contracts="2",
                  actual_option_position="0")
    for _ in range(2):
        b = deepcopy(b)
        assert b.fill(notice) == "QUARANTINE"
    assert b.fill(P1) == "QUARANTINE"
    assert [a[0] for a in b.audit[:2]] == ["UNSUPPORTED_ASSIGNMENT", "DUPLICATE"]
    assert b.audit[-1] == (P1, "QUARANTINE")
    assert len(b.assignments) == len(b.alarms) == 1
    assert not b.inbox and not b.pending and not b.outbox and not b.calls and not b.grant
    assert state(b) == (1000, 0, 0, 0) and not b.contracts
    assert b.fill(dict(notice, assigned_contracts="2")) == "QUARANTINE"
    assert b.audit[-1][0] == "ASSIGNMENT_CONFLICT" and len(b.assignments) == 1
    assert len(b.alarms) == 2 and not b.batches


@pytest.mark.parametrize("e,m", [(7, 25), (5, 27), (7, 27)])
def test_status_conflict_blocks_new_execution_until_adjudication(e, m):
    b = start()
    assert b.fill(P1) == "BOOKED"
    original = deepcopy((b.events, b.messages))
    ids = event(e, m)
    status = dict(CHAIN[3], event_id=ids["event_id"], payload=dict(
        CHAIN[3]["payload"], report_id=ids["payload"]["report_id"], status="PARTIAL"))
    later = event(9, 29, "fill-rogue", qty_delta="2", source_sequence="9")
    if (e, m) == (7, 27):
        assert b.fill(status) == "STATUS"
        assert b.fill(later) == "BOOKED" and state(b) == (940, 6, 40, 2)
        return
    for _ in range(2):
        assert b.fill(status) == "QUARANTINE"
        b = deepcopy(b)
        assert b.fill(later) == "QUARANTINE" and b.order_conflicts
        assert (b.events, b.messages) == original and state(b) == (960, 4, 60, 1)
    s = source(b)
    s.matches[1]["economics"] = economics(later["payload"])
    s.totals.update(qty=6, leaves=4, cash="940.00")
    journal_fixture(s)
    assert reconcile(b, s, None) == "HOLD" and b.order_conflicts
    before = deepcopy(vars(b))
    with pytest.raises(RuntimeError, match="H5"):
        reconcile(b, s, s.packet(), abort=True)
    assert vars(b) == before
    for _ in range(2):
        assert reconcile(b, s, s.packet()) == "MATCHED"
        assert not b.order_conflicts and not b.awaiting
        assert (b.events, b.messages) == original
    assert b.fill(later) == b.fill(later) == "DUPLICATE"
    assert b.fill(status) == "QUARANTINE" and b.order_conflicts
    assert all(b.events[k] == v for k, v in original[0].items())
    assert all(b.messages[k] == v for k, v in original[1].items())
    assert state(b) == (940, 6, 40, 2)


def test_expired_ready_with_unreadable_intents_stays_frozen_on_restart():
    b = Model()
    assert b.receive(ORDER) == "NEW"
    b.now = b.quote_at = b.positions_at = 60001
    b.intents = None
    for _ in range(2):
        b = deepcopy(b)
        assert b.claim_attempt(REF, 1) is False
        assert b.frozen and b.receive(ORDER) == "ACCOUNT_FROZEN"
        assert b.pending == b.outbox == {REF}
        assert b.reserved == 100 and not b.releases and not b.calls and not b.attempts


def test_accepted_order_blocks_new_intent_across_repeated_missing_proof():
    b = start(ack=False)
    other = dict(ORDER, intent_id="J", idempotency_key="J")
    for elapsed in (0, 29999, 30000):
        b = deepcopy(b)
        b.now = elapsed
        assert reconcile(b, None, None) == "HOLD"
        assert b.unknown() == ("NEEDS_REVIEW" if elapsed >= 30000 else "UNKNOWN")
        assert b.receive(other) == "ACCOUNT_FROZEN"
        assert b.receive(ORDER) == "REPLAY" and not b.claim_attempt(REF, 1)
        assert b.calls == len(b.orders) == 1 and not b.releases and b.reserved == 100


@pytest.mark.parametrize("abort", [True, False], ids=["H5", "H6"])
@pytest.mark.parametrize("phase", ["before-accept", "before-map", "mapped"])
def test_intake_binding_survives_restart(phase, abort):
    if phase == "before-accept":
        b = Model()
        assert b.receive(ORDER) == "NEW" and b.claim_attempt(REF, 1)
    else:
        b = start(ack=phase == "mapped")
    if abort:
        with pytest.raises(RuntimeError, match="H5"):
            b.fill(P1, abort=True)
        assert b.inbox == [P1] and not b.delivery_receipts
        assert b.inbox[0].intake.mapped == (phase == "mapped")
        if phase == "before-accept":
            assert b.dispatch(b.attempt) == "RECORDED"
    else:
        assert b.fill(P1) == ("BOOKED" if phase == "mapped" else "QUARANTINE")
    b = deepcopy(b)
    b.mapped.update(b.orders)
    b.fill(CHAIN[3])  # A status can drain the queue but cannot change P1's binding.
    receipt = b.delivery_receipts[1]
    assert (receipt.accepted is None) == (phase == "before-accept")
    assert receipt.mapped == (phase == "mapped")
    assert (1 in b.callback_links) == (phase != "before-accept")
    assert b.audit[0][1] == ("BOOKED" if receipt.mapped else "QUARANTINE")
    assert state(b) == ((960, 4, 60, 1) if receipt.mapped else (1000, 0, 100, 0))
    assert not b.inbox


@pytest.mark.parametrize("damage", ["legacy", "changed", "wrong-fact"])
def test_missing_or_corrupt_pending_binding_cannot_be_reconstructed(damage):
    from dataclasses import replace

    b = start(ack=False)
    with pytest.raises(RuntimeError, match="H5"):
        b.fill(P1, abort=True)
    if damage == "legacy":
        b.inbox[0] = dict(b.inbox[0])
    elif damage == "changed":
        b.inbox[0]["payload"]["price"] = "9.00"
    else:
        b.inbox[0].intake = replace(b.inbox[0].intake, mapped=True)
    b.mapped.update(b.orders)
    assert b.fill(CHAIN[3]) == "QUARANTINE"
    assert b.frozen and len(b.inbox) == 2 and not b.delivery_receipts
    assert not b.events and not b.messages and state(b) == (1000, 0, 100, 0)


@pytest.mark.parametrize("expired", [False, True])
@pytest.mark.parametrize("fault", [
    "intent", "receipt", "orphan", "watermark", "grant", "callback", "alias", "version",
])
def test_incomplete_ready_history_blocks_claim_and_expiry(expired, fault):
    from dataclasses import replace

    b = Model()
    assert b.receive(ORDER) == "NEW"
    if expired:
        b.now = b.quote_at = b.positions_at = 60001
    if fault == "intent":
        b.intent = None
    elif fault == "receipt":
        b.delivery_receipts = None
    elif fault == "orphan":
        b.audit.append(("RELEASE", b.decision["payload"]["reservation_id"], 13))
    elif fault == "watermark":
        b.watermark = 13
    elif fault == "grant":
        b.issued = b.grant = replace(b.grant, expires=0)
    elif fault == "callback":
        b.callback_fills.add("fill-5")
    elif fault == "alias":
        b.events[P1["event_id"]] = P1
    else:
        b.callback_proof_version = 2
    original = deepcopy(b.audit)
    for _ in range(2):
        b = deepcopy(b)
        assert b.claim_attempt(REF, 1) is False
        assert b.frozen and b.pending == b.outbox == {REF}
        assert not b.attempts and b.consumed_by is None and not b.calls and not b.orders
        assert b.reserved == 100 and not b.releases and b.audit == original


@pytest.mark.parametrize("committed", [False, True], ids=["pending", "committed"])
def test_mapping_loss_cannot_downgrade_a_mapped_receipt(committed):
    b = start()
    if committed:
        assert b.fill(P1) == "BOOKED"
    else:
        with pytest.raises(RuntimeError, match="H5"):
            b.fill(P1, abort=True)
    b = deepcopy(b)
    b.mapped.clear()
    expected = state(b)
    before = deepcopy(b.delivery_receipts)
    assert b.fill(LATE) == "QUARANTINE"
    assert b.inbox == ([LATE] if committed else [P1, LATE])
    assert b.frozen and b.delivery_receipts == before and state(b) == expected
