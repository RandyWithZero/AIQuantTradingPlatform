"""Prepare one synthetic opening for the *first* start-existing of the real service.

From read-only /src, choose one per dedicated, empty /work in the isolated demo:
    PYTHONPATH=/src python -B tests/personal/prepare_delayed.py US-S
    PYTHONPATH=/src python -B tests/personal/prepare_delayed.py HK-S

Keep stdout outside /work. Require exit 0 and continuous exclusive custody of
the original mount. Match route, device, inode and SHA-256 before handing the
same file to sh ops/personal/offline.sh start-existing. Recovery writes a
RECONCILED record, so the digest is only for the pre-open handoff. On failure
preserve the directory and stop. Never start-new, resume or tick again.
"""
import argparse
import hashlib
import json
import os
from contextlib import closing
from pathlib import Path

from backend.personal import broker, engine
from observe_reports import identity
from test_demo import OPENING_CASES, committed_opening, start, tick_opening


def prepare(work, route):
    if not __debug__:
        raise RuntimeError("FIXTURE_REQUIRES_ASSERTIONS")
    (_, currency, qty, price, at), = [case for case in OPENING_CASES if case[0] == route]
    if work.is_symlink() or any(work.iterdir()):
        raise ValueError("EMPTY_WORK_REQUIRED")
    path = work / "demo.sqlite3"
    with closing(engine.Engine(path, db_mode="new")) as demo:
        original = os.fstat(demo.file.fileno())
        start(demo, route=route, qty=qty)
        decision = tick_opening(demo, route, at, 4999)
        state = demo.state()
        assert os.path.samestat(original, identity(path))

    # Inspect committed bytes read-only. Leave RUNNING -> PAUSED to the service.
    assert os.path.samestat(original, identity(path))
    oms, ledger, postings = committed_opening(path)
    assert oms["status"] == state["status"] == "RUNNING"
    assert oms["config"] == state["config"] == dict(engine.DEFAULT, route=route, qty=qty)
    tick = dict(route=route, at=at, price_minor=price)
    assert oms["quotes"] == state["quotes"] == [tick]
    row, = oms["orders"]
    key = engine.digest(["SIMULATOR", "A", "demo", route, at])
    order = dict(tick, order_id="I" + key, strategy="demo", currency=currency, qty=qty,
                 decision_at=decision, side="BUY", status="FILLED", reason=None, exit_id=None)
    assert state["orders"] == [order]
    assert (row["at"], row["decision_at"], row["status"]) == (at, decision, "FILLED")
    fill = dict(tick, at=decision, order_id="I" + key, execution_id="X" + key, strategy="demo",
                currency=currency, qty=qty, fee_minor=100)
    assert ledger["fills"] == state["fills"] == [broker.verified_fill(row)] == [fill]
    cost = price * qty
    assert postings == [("MARK", tick, 0, 0, 0), ("BUY", fill, cost, 100, cost + 100)]
    assert ledger["accounts"] == [
        dict(currency=c, cash_minor=1_000_000 - cost - 100, shares=qty) if c == currency
        else dict(currency=c, cash_minor=1_000_000, shares=0) for c in ("USD", "HKD")]
    assert state["accounts"] == [dict(a, reserved_minor=0, reserved_shares=0) for a in ledger["accounts"]]

    with path.open("rb") as source:
        assert os.path.samestat(original, os.fstat(source.fileno()))
        checksum = hashlib.file_digest(source, "sha256").hexdigest()
    assert os.path.samestat(original, identity(path)) and list(work.iterdir()) == [path]
    return dict(route=route, database=str(path), device=original.st_dev, inode=original.st_ino,
                sha256=checksum, quote=tick, order=state["orders"][0], fill=ledger["fills"][0],
                accounts=state["accounts"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("route", choices=[case[0] for case in OPENING_CASES])
    args = parser.parse_args()
    os.umask(0o077)
    print(json.dumps(prepare(Path("/work"), args.route), sort_keys=True))
