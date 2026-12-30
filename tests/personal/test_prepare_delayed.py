"""Fixture handoff controls on temporary files, separate from the browser's /work."""
import hashlib
from contextlib import closing
from os.path import samestat

import pytest

from backend.personal.engine import Engine
from prepare_delayed import prepare
from test_demo import committed_opening


@pytest.mark.parametrize("route,minute", [("US-S", "13:30"), ("HK-S", "05:00")], ids=["US-S", "HK-S"])
def test_delayed_handoff(tmp_path, route, minute):
    receipt = prepare(tmp_path, route)
    path = tmp_path / "demo.sqlite3"
    original = path.stat()
    assert receipt["route"] == route and receipt["database"] == str(path)
    assert (receipt["device"], receipt["inode"]) == (original.st_dev, original.st_ino)
    assert receipt["quote"]["at"] == receipt["order"]["at"] == f"2026-03-09T{minute}:00.000Z"
    assert receipt["order"]["decision_at"] == receipt["fill"]["at"] == f"2026-03-09T{minute}:04.999Z"
    with pytest.raises(ValueError, match="^EMPTY_WORK_REQUIRED$"):
        prepare(tmp_path, "HK-S" if route == "US-S" else "US-S")
    assert hashlib.sha256(path.read_bytes()).hexdigest() == receipt["sha256"]
    before, ledger, journal = committed_opening(path)
    assert before["status"] == "RUNNING"
    assert all(log["code"] != "RECONCILED" for log in before["logs"])
    with closing(Engine(path, db_mode="existing")) as demo:
        state = demo.state()
        assert state["status"] == "PAUSED" and state["logs"][-1]["code"] == "RECONCILED"
        assert state["orders"] == [receipt["order"]] and state["fills"] == [receipt["fill"]]
        assert state["quotes"] == [receipt["quote"]] and state["accounts"] == receipt["accounts"]
    after, reread, postings = committed_opening(path)
    assert samestat(original, path.stat())
    assert after["orders"] == before["orders"] and reread == ledger and postings == journal
