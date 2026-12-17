import json
import sqlite3
import subprocess
import sys
from contextlib import closing

import pytest

from backend.oms import history


@pytest.fixture(params=["US-P", "HK-P"])
def series(tmp_path, request):
    route = request.param
    path = tmp_path / "history.db"
    history.create(path, route)
    return path, route, history.samples(route)


def test_partial_restart_and_duplicate_assignment(series):
    path, route, rows = series
    run = subprocess.run([sys.executable, "-c", """
import os, sys
from backend.oms.history import replay, samples
path, route = sys.argv[1:]
for raw in samples(route)[:2]:
    replay(path, route, raw)
os._exit(37)
""", str(path), route], check=False)
    assert run.returncode == 37
    assert history.restore(path, route) == rows[:2]
    assert history.replay(path, route, rows[1]) == "DUPLICATE"
    assert [history.replay(path, route, raw) for raw in rows[2:]] == [
        "CANCEL_PENDING", "CANCELLED", "EXPIRED"]
    assert history.restore(path, route) == rows
    assert all(history.replay(path, route, raw) == "DUPLICATE" for raw in rows)
    last = json.loads(rows[-1])
    assert last["binding"]["terms"]["expires_at"] == last["at"]
    assert last["binding"]["calendar_version"] == route[:2].lower() + "-opt-2"


@pytest.mark.parametrize("change", ["alias", "event_id", "contracts", "at", "binding", "route"])
def test_wrong_alias_or_content_keeps_original(series, change):
    path, route, rows = series
    assert history.replay(path, route, rows[0]) == "PENDING"
    row = json.loads(rows[1])
    row[change] = json.loads(history.samples("US-P" if route == "HK-P" else "HK-P")[0])[change]
    forged = json.dumps(row, sort_keys=True, separators=(",", ":")).encode()
    assert history.replay(path, route, forged) == "UNBOUND_EVENT"
    assert history.replay(path, route, rows[-1]) == "GAP"
    assert history.restore(path, route) == rows[:1]
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT raw FROM quarantine ORDER BY rowid").fetchall() == [(forged,), (rows[-1],)]
    assert history.replay(path, route, rows[1]) == "PARTIAL_ASSIGNMENT"


def test_missing_page_detected_on_restart(series):
    path, route, rows = series
    for raw in rows:
        history.replay(path, route, raw)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("DELETE FROM events WHERE seq=2")
    with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
        history.restore(path, route)
    with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
        history.replay(path, route, rows[1])


def test_no_stock_side_effects(series, db):
    path, route, rows = series
    before = db.execute("SELECT * FROM oms_control").fetchall()
    for raw in (*rows, *reversed(rows)):
        history.replay(path, route, raw)
    assert db.execute("SELECT * FROM oms_control").fetchall() == before
    assert db.execute("SELECT * FROM oms_fact").fetchall() == []
    with closing(sqlite3.connect(path)) as journal:
        assert set(journal.execute("SELECT name FROM sqlite_master WHERE type='table'")) == {
            ("history",), ("events",), ("quarantine",)}
