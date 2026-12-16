"""Rejection checkpoints in the contract model only. Child exits do not model a DB crash."""
import json
import os
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from simulator import CHAIN, Model, ORDER, REF
from test_fences import ADJUSTED, D, M, O, X
from test_vectors import PREVIEW, preview_errors


CASES = {
    "complete": (ADJUSTED, [O]),
    "missing_multiplier_empty_delivery": (
        {**{k: v for k, v in ADJUSTED.items() if k != "multiplier"}, "deliverable": {}}, [M, D]),
    "bad_delivery_unit": (
        dict(ADJUSTED, deliverable=dict(ADJUSTED["deliverable"], qty_unit="CONTRACT")), [D]),
    "bad_preview_unit": (dict(ADJUSTED, qty_unit="SHARE"), [X]),
}


def observe(b):
    # Single intent. Historical rows are retained after consumption in this model.
    return dict(trade_intent=len(b.intents), trade_key=len(set(b.intents)), pending=len(b.pending),
                claimable=len(b.pending & b.outbox), successful_claim=len(b.attempts),
                allow_decision=int(b.grant is not None and b.decision["payload"]["allowed"]),
                authorization_issued=int(b.grant is not None),
                authorization_consumed=int(b.consumed_by is not None),
                reservation_rows=len(b.allocations), trade_outbox=len(b.outbox),
                attempt=int(b.attempt is not None), order=len(b.mapped), gateway_calls=b.calls,
                accepted=len(b.orders), execution=len(b.fills), ledger_batch=len(b.batches))


def snapshot(b):
    return dict(increments=observe(b), cash=str(b.cash), reserved=str(b.reserved),
                shares=b.shares, contracts=b.contracts, rejections=b.rejections)


def worker(case, window, store):
    b = Model(options_only=True)

    def interrupt(phase, current):
        if phase == window:
            # The independent parent reads this checkpoint after the worker is gone.
            store.write_text(json.dumps(snapshot(current)))
            os._exit(71 if phase == "before_commit" else 72)

    b.receive(CASES[case][0], observe=interrupt)
    raise AssertionError("checkpoint not reached")


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("path", ["preview", "stock_intake", "exception", "exit", "ack_lost"])
def test_no_trade_at_any_checkpoint(case, path, tmp_path):
    value, expected = CASES[case]
    assert PREVIEW.is_valid(value) == (expected == [O])
    assert preview_errors(value) == expected
    b = Model(options_only=True)
    assert b.grant is b.decision is None
    request = (dict(value, intent_id="O", idempotency_key="qa-sim-a-o-001")
               if path == "stock_intake" else value)
    # Added correlation fields are a structural error after multiplier and delivery checks.
    primary = X if path == "stock_intake" and expected == [O] else expected[0]
    checkpoints = []

    def check(label, state):
        assert len(state["increments"]) == 16 and not any(state["increments"].values())
        assert (state["cash"], state["reserved"], state["shares"], state["contracts"]) == (
            "1000.00", "0.00", 0, 0)
        checkpoints.append((label, state["increments"]))

    check("baseline", snapshot(b))
    if path in ("exit", "ack_lost"):
        store = tmp_path / "checkpoint.json"
        window = "before_commit" if path == "exit" else "before_reply"
        child = subprocess.run([sys.executable, __file__, case, window, str(store)], timeout=20)
        assert child.returncode == (71 if path == "exit" else 72)
        state = json.loads(store.read_text())
        check(window, state)
        assert state["rejections"] == ([] if path == "exit" else [expected])
        # Only the rejection history can differ from the baseline after a verified zero delta.
        b.rejections = state["rejections"]
    elif path == "exception":
        def interrupt(phase, current):
            assert phase == "before_commit"
            check(phase, snapshot(current))
            raise RuntimeError("interrupted")

        with pytest.raises(RuntimeError, match="interrupted"):
            b.receive(request, observe=interrupt)
        assert not b.rejections
    else:
        assert b.receive(request) == primary
    check("after", snapshot(b))
    b = deepcopy(b)
    check("restart", snapshot(b))
    for action in ("poll", "poll", "redeliver", "redeliver", "poll", "restart"):
        if action == "redeliver":
            assert b.receive(request) == primary
        elif action == "poll":
            assert not b.claim_attempt("O", 1) and not b.claim_attempt(REF, 1)
        else:
            b = deepcopy(b)
        check(action, snapshot(b))
    print(json.dumps(dict(case=case, path=path, checkpoints=checkpoints)))


def test_positive_control_activates_each_model_counter():
    b = Model()
    assert b.receive(ORDER) == "NEW"
    initial = observe(b)
    assert b.claim_attempt(REF, 1)
    assert b.dispatch(b.attempt) == "RECORDED"
    b.mapped.update(b.orders)
    event = dict(CHAIN[4], payload=dict(CHAIN[4]["payload"], qty_delta="10"))
    assert b.fill(event) == "BOOKED"
    assert (b.cash, b.shares, b.reserved) == (900, 10, 0)
    for key, value in observe(b).items():
        assert max(initial[key], value) == 1, key


if __name__ == "__main__":
    worker(sys.argv[1], sys.argv[2], Path(sys.argv[3]))
