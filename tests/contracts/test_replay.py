"""Finite replay scenarios. Each transition assumes an atomic commit."""
from itertools import permutations

import pytest

from simulator import CHAIN, Model, ORDER, REF

FIRST, SECOND = CHAIN[-2:]


def test_two_replays_and_two_deliveries_all_atomic_interleavings():
    # One original and two replays, each followed by an outbox poll.
    schedules = set(permutations("RRRDDD"))
    checked = 0
    for steps in schedules:
        if any(steps[:j].count("D") > steps[:j].count("R") for j in range(1, 7)):
            continue
        book = Model()
        for step in steps:
            if step == "R":
                book.receive(ORDER)
            elif book.claim_attempt(REF, 1):
                assert book.dispatch(book.attempt) == "RECORDED"
            assert len(book.orders) <= 1
        assert (len(book.intents), book.reserved, book.calls, len(book.orders)) == (1, 100, 1, 1)
        checked += 1
    assert checked == 5


def test_conflicting_payload_and_new_key_do_not_reserve_again():
    book = Model()
    assert book.receive(ORDER) == "NEW"
    assert book.receive(dict(ORDER, qty="11")) == "INTENT_CONFLICT"
    assert book.receive(dict(ORDER, idempotency_key="another")) == "INTENT_CONFLICT"
    assert book.reserved == 100 and book.pending == {REF}


@pytest.mark.parametrize("accepted", [False, True])
def test_unknown_blocks_resubmission_before_and_after_acceptance(accepted):
    book = Model()
    book.receive(ORDER)
    assert book.claim_attempt(REF, 1)
    if accepted:
        assert book.dispatch(book.attempt) == "RECORDED"
    # Recovery has only local attempt evidence until reconciliation.
    book.epoch += 1
    for _ in range(2):
        assert book.receive(ORDER) == "REPLAY"
        assert not book.claim_attempt(REF, 2)
        assert book.receive(dict(ORDER, intent_id="other", idempotency_key="other")) == "ACCOUNT_FROZEN"
    assert book.calls == len(book.orders) == int(accepted)
    assert book.reserved == 100
    book.mapped.update(book.orders)
    assert bool(book.attempts - book.mapped) is not accepted
    assert not book.claim_attempt(REF, 2)


def test_old_lease_loses_before_claim():
    book = Model()
    book.receive(ORDER)
    book.epoch += 1
    assert not book.claim_attempt(REF, 1)
    assert book.claim_attempt(REF, 2)
    assert book.gateway(REF, 2, book.attempt) == "RECORDED"
    assert book.calls == len(book.orders) == 1


def test_paused_after_claim_stale_call_is_observable():
    book = Model()
    book.receive(ORDER)
    assert book.claim_attempt(REF, 1)
    book.epoch += 1
    assert book.gateway(REF, 1, book.attempt) == "STALE_FENCE"
    assert not book.claim_attempt(REF, 2)
    assert (book.calls, len(book.orders), book.reserved) == (1, 0, 100)


def test_gateway_duplicate_is_not_an_extra_submission():
    book = Model()
    book.receive(ORDER)
    assert book.claim_attempt(REF, 1)
    assert book.dispatch(book.attempt) == "RECORDED"
    assert book.gateway(REF, 1, book.attempt) == "DUPLICATE"  # explicit fault, never an OMS retry
    assert book.calls == 2 and len(book.orders) == 1


def test_fill_permutations_and_conflict():
    reports = (FIRST, SECOND)
    permutations_seen = set(permutations((0, 0, 0, 1, 1)))
    assert len(permutations_seen) == 10
    for order in permutations_seen:
        book = Model()
        book.receive(ORDER)
        assert book.claim_attempt(REF, 1)
        assert book.dispatch(book.attempt) == "RECORDED"
        book.mapped.update(book.orders)
        outcomes = [book.fill(reports[index]) for index in order]
        assert outcomes.count("BOOKED") == 2 and outcomes.count("DUPLICATE") == 3
        duplicate = dict(FIRST, event_id=FIRST["event_id"][:-1] + "8",
                         payload=dict(FIRST["payload"], source_sequence="99"))
        conflict = dict(FIRST, event_id=FIRST["event_id"][:-1] + "9",
                        payload=dict(FIRST["payload"], report_id=REF, price="9.00"))
        assert book.fill(duplicate) == "DUPLICATE"
        assert book.fill(conflict) == "EXECUTION_CONFLICT"
        assert (book.cash, book.shares, book.reserved, len(book.fills)) == (900, 10, 0, 2)
