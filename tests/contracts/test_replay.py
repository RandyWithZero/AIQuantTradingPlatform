"""Finite, sequential specification model. Atomic steps are assumptions to test in integration."""
import json
from decimal import Decimal
from itertools import permutations
from pathlib import Path

import pytest


CHAIN = json.loads((Path(__file__).resolve().parents[2] /
                    "contracts/v1/examples/chain.json").read_text(encoding="utf-8"))
ORDER = CHAIN[1]["payload"]
FIRST, SECOND = (e["payload"] for e in CHAIN[-2:])


class Model:
    """One allowed namespace, one intent. No transport, credentials or persistent storage."""

    def __init__(self):
        self.intents = {}
        self.pending = set()
        self.attempts = set()
        self.orders = set()  # authoritative simulator records
        self.mapped = set()  # locally confirmed references
        self.calls = 0
        self.epoch = 1
        self.fills = {}
        self.cash = Decimal("1000.00")
        self.shares = 0
        self.reserved = Decimal("0.00")

    def receive(self, order):
        key = order["idempotency_key"]
        if key in self.intents:
            return "REPLAY" if self.intents[key] == order else "INTENT_CONFLICT"
        if any(o["intent_id"] == order["intent_id"] for o in self.intents.values()):
            return "INTENT_CONFLICT"
        if self.attempts - self.mapped:
            return "ACCOUNT_FROZEN"
        self.intents[key] = order.copy()
        self.pending.add(order["intent_id"])
        self.reserved += int(order["qty"]) * Decimal(order["limit_price"])
        return "NEW"

    def claim_attempt(self, ref, epoch):
        if epoch != self.epoch or ref not in self.pending:
            return False
        self.pending.remove(ref)
        self.attempts.add(ref)
        return True

    def gateway(self, ref, epoch):
        self.calls += 1
        if epoch != self.epoch:
            return "STALE_FENCE"
        if ref not in self.attempts:
            return "NO_ATTEMPT"
        if ref in self.orders:
            return "DUPLICATE"
        self.orders.add(ref)
        return "RECORDED"

    def fill(self, report):
        key = (report["source"], report["execution_id"])
        signature = {k: v for k, v in report.items() if k not in ("report_id", "source_sequence")}
        if key in self.fills:
            return "DUPLICATE" if signature == self.fills[key] else "EXECUTION_CONFLICT"
        assert report["client_order_ref"] in self.orders
        qty = int(report["qty_delta"])
        assert 0 < qty <= int(ORDER["qty"]) - self.shares
        assert Decimal(report["price"]) <= Decimal(ORDER["limit_price"])
        self.fills[key] = signature
        self.cash -= qty * Decimal(report["price"]) + Decimal(report["fee"])
        self.shares += qty
        self.reserved -= qty * Decimal(ORDER["limit_price"])
        return "BOOKED"


REF = ORDER["intent_id"]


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
                assert book.gateway(REF, 1) == "RECORDED"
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
        assert book.gateway(REF, 1) == "RECORDED"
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
    assert book.gateway(REF, 2) == "RECORDED"
    assert book.calls == len(book.orders) == 1


def test_paused_after_claim_stale_call_is_observable():
    book = Model()
    book.receive(ORDER)
    assert book.claim_attempt(REF, 1)
    book.epoch += 1
    assert book.gateway(REF, 1) == "STALE_FENCE"
    assert not book.claim_attempt(REF, 2)
    assert (book.calls, len(book.orders), book.reserved) == (1, 0, 100)


def test_gateway_duplicate_is_not_an_extra_submission():
    book = Model()
    book.receive(ORDER)
    assert book.claim_attempt(REF, 1)
    assert book.gateway(REF, 1) == "RECORDED"
    assert book.gateway(REF, 1) == "DUPLICATE"  # explicit fault, never an OMS retry
    assert book.calls == 2 and len(book.orders) == 1


def test_fill_permutations_and_conflict():
    reports = (FIRST, SECOND)
    permutations_seen = set(permutations((0, 0, 0, 1, 1)))
    assert len(permutations_seen) == 10
    for order in permutations_seen:
        book = Model()
        book.receive(ORDER)
        assert book.claim_attempt(REF, 1)
        assert book.gateway(REF, 1) == "RECORDED"
        outcomes = [book.fill(reports[index]) for index in order]
        assert outcomes.count("BOOKED") == 2 and outcomes.count("DUPLICATE") == 3
        assert book.fill(dict(FIRST, source_sequence="99")) == "DUPLICATE"
        assert book.fill(dict(FIRST, price="9.00")) == "EXECUTION_CONFLICT"
        assert (book.cash, book.shares, book.reserved, len(book.fills)) == (900, 10, 0, 2)
