import json
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from backend.oms import offline
from backend.options.chain import Context
from backend.options.lifecycle.index import read_index, verify_pages


ROOT = Path(__file__).resolve().parents[2]
CONTEXT = Context(**json.loads((ROOT / "fixtures/synthetic/options/market.json").read_bytes())["context"])


@pytest.fixture
def journal(tmp_path):
    path = tmp_path / "offline.db"
    offline.create(path, CONTEXT)
    return path


def test_restart_four_cursors(journal):
    run = subprocess.run([sys.executable, "-c", """
import os, sys
from tests.oms.test_index import CONTEXT, offline, read_index
for n, route in enumerate(offline.ROUTES, 1):
    for raw in read_index(route=route, context=CONTEXT).pages[:n]:
        assert offline.append(sys.argv[1], route, CONTEXT, raw) == "APPENDED"
os._exit(37)
""", str(journal)], check=False)
    assert run.returncode == 37
    for n, route in enumerate(offline.ROUTES, 1):
        index = read_index(route=route, context=CONTEXT)
        assert offline.restore(journal, route, CONTEXT) == index.pages[:n]
        for i, page in enumerate(index.pages, 1):
            code = offline.append(journal, route, CONTEXT, page)
            assert code == ("DUPLICATE" if i <= n else "APPENDED")
            assert offline.restore(journal, route, CONTEXT) == index.pages[:max(n, i)]
        for _ in range(2):
            for raw in reversed(index.pages):
                assert offline.append(journal, route, CONTEXT, raw) == "DUPLICATE"
        saved = offline.restore(journal, route, CONTEXT)
        assert verify_pages(saved, route=route, context=CONTEXT) == index
        print("OFFLINE", route, n, [json.loads(p)["event"]["id"] for p in saved])
    with closing(sqlite3.connect(journal)) as db:
        assert db.execute("SELECT count(*) FROM pages").fetchone() == (26,)
        assert db.execute("SELECT count(*) FROM quarantine").fetchone() == (0,)


@pytest.mark.parametrize("route", offline.ROUTES)
def test_rejected_pages_and_corrupt_prefix(journal, route):
    pages = read_index(route=route, context=CONTEXT).pages
    other = read_index(route="HK-C" if route == "US-C" else "US-C", context=CONTEXT)
    assert offline.append(journal, route, CONTEXT, pages[0]) == "APPENDED"
    change = json.loads(pages[0])
    change["event"]["qty"] += 1
    cases = [(pages[2], "SEQUENCE_INVALID"), (other.pages[0], "ROUTE_MISMATCH"),
             (pages[1].replace(b"option-history-1", b"offline-history-1"), "VERSION_INVALID"),
             (json.dumps(change).encode(), "EVENT_CONFLICT")]
    for raw, reason in cases:
        assert offline.append(journal, route, CONTEXT, raw) == reason
        assert offline.restore(journal, route, CONTEXT) == pages[:1]
    with closing(sqlite3.connect(journal)) as db, db:
        assert db.execute("SELECT raw, reason FROM quarantine ORDER BY rowid").fetchall() == cases
        db.execute("DELETE FROM pages WHERE route=?", (route,))
    with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
        offline.restore(journal, route, CONTEXT)
    with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
        offline.append(journal, route, CONTEXT, pages[0])
