"""Read-only checkpoints with an active, nonempty dual-currency trading ledger."""

import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import asdict, replace
from hashlib import sha256

import pytest

from backend.core.markets.prefix import trial_prefix
from backend.core.markets.samples import encode
from backend.oms import offline
from backend.oms.handoff import evidence
from backend.options.lifecycle.index import read_index
from tests.core_markets.test_booking import matched, settle, start
from tests.oms.test_handoff import lab
from tests.oms.test_index import CONTEXT


@pytest.mark.parametrize("route", offline.ROUTES)
def test_prefix_restart_and_misroute(lab, tmp_path, route):
    t = lab("LOST")
    b = start(t)
    settle(t, b, matched(t, "US-S"), "BOOKED")
    settle(t, b, matched(t, "HK-S"), "BOOKED")
    path = tmp_path / "relay.db"

    def read():
        with t.connect() as db:
            return (b.observe(db), evidence(db), t.source.counts(), t.account.issuer.counts,
                    t.account.issuer.audit)

    baseline = read()
    assert baseline[0]["positions"] == {"US-S": 4, "HK-S": 100, **dict.fromkeys(offline.ROUTES, 0)}
    offline.create(path, CONTEXT)
    idx = read_index(route=route, context=CONTEXT)
    pages = idx.pages
    previous = ()
    for i, raw in enumerate(pages, 1):
        assert offline.append(path, route, CONTEXT, raw) == "APPENDED"
        trial = trial_prefix(path, route, CONTEXT, previous=previous)
        assert trial.complete == (i == len(pages))
        assert trial.pages == pages[:i]
        assert trial.rows == tuple(asdict(row) for row in idx.projection.rows[:i])
        previous = trial.pages
        print("OFFLINE", route, i, sha256(raw).hexdigest(), trial.rows[-1])
        if i == 2:
            resumed = subprocess.run([sys.executable, "-c", """
import sys
from backend.core.markets.prefix import trial_prefix
from tests.oms.test_index import CONTEXT
result = trial_prefix(sys.argv[1], sys.argv[2], CONTEXT)
assert len(result.rows) == 2 and not result.complete
""", str(path), route], check=False)
            assert resumed.returncode == 0
        assert read() == baseline
    for _ in range(2):
        for raw in reversed(pages):
            assert offline.append(path, route, CONTEXT, raw) == "DUPLICATE"
        assert trial_prefix(path, route, CONTEXT, previous=previous) == trial
        assert read() == baseline

    # The identical bytes have distinct trusted transport origins.
    raw = pages[0]
    b.access = replace(b.access, offline_digests=frozenset(sha256(x).hexdigest() for x in pages))
    target = route[:2]+"-S"
    item = dict(route=target, event_id="wrong", report_id="wrong", raw=raw)
    assert b.receive(t.db, source="OFFLINE_SAMPLE", **item) == "OFFLINE_REJECTED"
    v = b.observe(t.db)
    assert len(v["rejections"]) == 1 and v["rejections"][0][-1] == raw
    assert v["writes"] == dict(baseline[0]["writes"], rejection=1)
    assert v["audit"] == baseline[0]["audit"] and v["positions"] == baseline[0]["positions"]
    mimic = settle(t, b, item, "MISSING_ACCEPTANCE")
    assert mimic["frozen"] == "MISSING_ACCEPTANCE" and b.recover(t.db) == "FROZEN"
    assert len(mimic["audit"]) == len(v["audit"]) + 1
    assert mimic["balances"] == v["balances"] and mimic["positions"] == v["positions"]
    assert mimic["writes"] == dict(v["writes"], control=v["writes"]["control"]+2,
                                   audit=v["writes"]["audit"]+1, inbox=v["writes"]["inbox"]+1)
    assert read()[1:] == baseline[1:]


@pytest.mark.parametrize("route", offline.ROUTES)
def test_isolate_conflict_and_stop_at_gap(tmp_path, route):
    path = tmp_path / "relay.db"
    offline.create(path, CONTEXT)
    pages = read_index(route=route, context=CONTEXT).pages
    assert offline.append(path, route, CONTEXT, pages[0]) == "APPENDED"
    first = trial_prefix(path, route, CONTEXT)
    conflict = json.loads(pages[0])
    conflict["event"]["qty"] += 1
    for raw, reason in [(encode(conflict), "EVENT_CONFLICT"), (pages[2], "SEQUENCE_INVALID"),
                        (pages[1].replace(b"option-history-1", b"offline-history-1"), "VERSION_INVALID")]:
        assert offline.append(path, route, CONTEXT, raw) == reason
        assert trial_prefix(path, route, CONTEXT) == first
    with pytest.raises(ValueError, match="PREFIX_CHANGED"):
        trial_prefix(path, route, CONTEXT, previous=pages[:2])
    with closing(sqlite3.connect(path)) as db, db:
        assert db.execute("SELECT count(*) FROM quarantine").fetchone() == (3,)
        db.execute("DELETE FROM pages WHERE route=?", (route,))
    with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
        trial_prefix(path, route, CONTEXT)


def test_observation_detects_reverted_stock_writes(lab):
    t = lab()
    b = start(t)
    before = b.observe(t.db)
    # Positive control in a separate writer process. Never write an option.
    result = subprocess.run([sys.executable, "-c", """
import os, sys
from tests.oms.conftest import connect
db = connect(sys.argv[1])
with db.transaction():
    db.execute("UPDATE booking_position SET qty=1 WHERE route='US-S'")
    db.execute("UPDATE booking_position SET qty=0 WHERE route='US-S'")
with db.transaction():
    db.execute("UPDATE booking_funds SET cash=cash-1 WHERE currency='HKD'")
    os._exit(42)
""", t.schema], check=False)
    assert result.returncode == 42
    after = b.observe(t.db)
    assert after["positions"] == before["positions"] and after["balances"] == before["balances"]
    assert after["writes"] == dict(before["writes"], position=2, us_s=2, hkd=1, funds=1)
    print("REVERTED", before["writes"], after["writes"])
