"""Keep V, O and C separate. Resume V by original ordinal, never by economic similarity."""
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

import pytest

from backend.core.markets.prefix import trial_prefix
from backend.data.market_quotes import screen
from backend.oms import offline
from backend.options.lifecycle.index import read_index
from tests.core_markets.test_booking import snapshot
from tests.oms.conftest import connect
from tests.risk_markets.conftest import BOUNDARY, shift

from .conftest import funded
from .observer import LegacyWrites, marker, observe, profile, sample
from .plan import OPTIONS, STOCKS, quote, rows, wire
from .test_offline import core_events, position, vega


def child(trace, path, route, action):
    cmd = [sys.executable, "-m", "tests.acceptance.simulator.markets.test_continuity", str(trace), str(path), route, action]
    result = subprocess.run(cmd, timeout=20, check=False)
    assert result.returncode == (37 if action == "exit" else 0)


def worker(path, route, action):
    marker()
    if action == "rollback":
        with connect(str(path)) as db, db.transaction(force_rollback=True):
            db.execute("UPDATE booking_funds SET cash=cash+1 WHERE currency='USD'")
            db.execute("UPDATE booking_funds SET cash=cash-1 WHERE currency='USD'")
        return
    pages = read_index(route=route, context=BOUNDARY).pages
    if action == "exit":
        assert offline.append(path, route, BOUNDARY, pages[2]) == "APPENDED"
        os._exit(37)
    restored = trial_prefix(path, route, BOUNDARY)
    assert restored.pages == pages[:3] and not restored.complete


def compare(route, trial, i):
    expected = rows("vega", route)
    assert trial.complete == (i == len(expected))
    for row, ref in zip(trial.rows, expected[:i], strict=True):
        assert (trial.currency, row["event_id"], row["kind"], row["at"], row["target"] or "") == tuple(
            ref[k] for k in ("ccy", "event", "kind", "at", "target"))
        assert tuple(row[k] for k in ("cash_delta_minor", "shares_delta", "remaining", "cash_minor", "shares")) == tuple(
            int(ref[k]) for k in ("cash_delta", "shares_delta", "remaining", "trial_cash", "trial_shares"))


@pytest.mark.parametrize("route", OPTIONS)
def test_continuity(route, tmp_path, active):
    path, trace = tmp_path / "pages", tmp_path / "trace"
    case = route + "-V"
    original = vega(route)
    with observe(active, trace, route, "partial", case, [original, position(route)]):
        offline.create(path, BOUNDARY)
        index = read_index(route=route, context=BOUNDARY)
        assert index.history_raw == original
        pages = index.pages
    previous = ()
    for i, raw in enumerate(pages, 1):
        row = json.loads(raw)
        assert row["file_sha256"] == sha256(original).hexdigest()
        assert row["position_sha256"] == sha256(position(route)).hexdigest()
        assert (row["ordinal"], row["pointer"], row["event"]) == (
            i, f"/events/{i-1}", json.loads(original)["events"][i-1])
        with observe(active, trace, route, "partial" if i <= 3 else "restore", case, [raw]):
            if i == 3:
                child(trace, path, route, "exit")
            else:
                assert offline.append(path, route, BOUNDARY, raw) == "APPENDED"
        with observe(active, trace, route, "restore", case, [raw]):
            if i == 3:
                child(trace, path, route, "restart")
            assert offline.restore(path, route, BOUNDARY) == pages[:i]
        with observe(active, trace, route, "trial", case, [raw]):
            trial = trial_prefix(path, route, BOUNDARY, previous=previous)
            assert trial.pages == pages[:i]
            compare(route, trial, i)
            previous = trial.pages
            print("PREFIX", route, i, sha256(raw).hexdigest(), json.dumps(trial.rows[-1]))
        if i == 1:
            conflict = json.loads(raw)
            conflict["event"]["qty"] += 1
            for bad, reason in ((pages[2], "SEQUENCE_INVALID"), (wire(conflict), "EVENT_CONFLICT"),
                                (raw.replace(b"option-history-1", b"offline-history-1"), "VERSION_INVALID")):
                with observe(active, trace, route, "refusal", case, [bad]):
                    assert offline.append(path, route, BOUNDARY, bad) == reason
                    assert trial_prefix(path, route, BOUNDARY) == trial
        if i == 2:
            wrong = json.loads(pages[2])
            wrong["event"]["target"] = route + "/1"
            with observe(active, trace, route, "refusal", case, [wire(wrong)]):
                assert offline.append(path, route, BOUNDARY, wire(wrong)) == "EVENT_CONFLICT"
                assert trial_prefix(path, route, BOUNDARY) == trial
    for step in ("replay1", "replay2"):
        with observe(active, trace, route, step, case, pages):
            with ThreadPoolExecutor(1) as pool:
                pool.submit(marker).result()
                for raw in reversed(pages):
                    assert pool.submit(offline.append, path, route, BOUNDARY, raw).result() == "DUPLICATE"
            assert trial_prefix(path, route, BOUNDARY, previous=previous) == trial
    markers = [json.loads(line)[:2] for line in trace.read_text().splitlines()]
    assert len({pid for pid, _ in markers}) == 3
    assert len({tid for pid, tid in markers if pid == os.getpid()}) >= 2


@pytest.mark.parametrize("route", OPTIONS)
def test_backlog(lab, route, tmp_path):
    t, book = pair = funded(lab("LOST"))
    trace = tmp_path / "trace"
    raw = next(core_events(route))
    assert book.access.offline_digests == frozenset(r["sha256"] for r in rows("core-inputs"))
    for stock in STOCKS:
        case = route + "-TO-" + stock
        with observe(pair, trace, route, "misroute", case, [raw], allowed=dict(rejection=1)):
            item = dict(route=stock, event_id="CB-"+case, report_id=case, raw=raw)
            before = book.observe(t.db)
            assert book.receive(t.db, source="OFFLINE_SAMPLE", **item) == "OFFLINE_REJECTED"
            after = book.observe(t.db)
            assert after["rejections"][-1][1:] == (stock, item["event_id"], case, raw)
            assert after["audit"] == before["audit"] and after["inbox"] == before["inbox"]
    case = route + "-MIMIC"
    stock = route[:2] + "-S"
    pending = snapshot(t, stock)
    with observe(pair, trace, route, "misroute", case, [raw, pending["raw"]],
                 allowed=dict(inbox=2, audit=1, control=3)):
        n = book.receive(t.db, route=stock, event_id="CB-"+case, report_id=case, raw=raw)
        assert book.receive(t.db, **pending) == n + 1
        assert book.recover(t.db) == "MISSING_ACCEPTANCE"
        frozen = book.observe(t.db)
        assert frozen["frozen"] == frozen["audit"][n]["code"] == "MISSING_ACCEPTANCE"
        assert frozen["received"] == frozen["applied"] + 1 == n + 1
        assert frozen["inbox"][-2][-2:] == (None, raw) and frozen["inbox"][-1][-1] == pending["raw"]
        with t.connect() as db:
            assert book.recover(db) == "FROZEN"
            assert book.observe(db) == frozen
        print("BACKLOG", case, n, frozen["received"], json.dumps(frozen["audit"][n]))


@pytest.mark.parametrize("route", OPTIONS)
def test_custody_clock(route, tmp_path, active):
    [terms] = rows("preview", route)
    half = "2026-03-10T" + ("16:55" if route.startswith("US") else "03:55") + ":00.000Z"
    for end, left, right in [(half, "OPTIONS_DISABLED", "SESSION_CLOSED"),
                             (terms["cutoff_utc"], "OPTIONS_DISABLED", "TRADING_ENDED"),
                             (terms["expiry_utc"], "TRADING_ENDED", "EXPIRED")]:
        for at, expected in ((shift(end, -1), left), (end, right)):
            q = json.loads(quote("Q-" + route))
            q["snapshot"]["as_of"] = q["received_at"] = q["available_at"] = at
            raw = wire(q)
            with observe(active, tmp_path / "trace", route, "refusal" if expected != "OPTIONS_DISABLED"
                         else "preview", route + "-CLOCK", [raw]):
                try:
                    result = screen(route, at, raw).contract_status
                except ValueError as exc:
                    result = str(exc)
                print("CLOCK", route, at, result)
                assert result == expected


def test_legacy_oms_rollback(db, account):
    counters = LegacyWrites(db, account.db)
    before = counters.read()
    schema, = db.execute("SELECT current_schema()").fetchone()
    with connect(schema) as other, other.transaction(force_rollback=True):
        other.execute("""INSERT INTO oms_fact VALUES ('attempt','control','{"attempt_id":"control"}')""")
        other.execute("UPDATE oms_control SET revision=revision+1")
        other.execute("INSERT INTO oms_audit VALUES (1,'control','rollback','a','b','{}')")
    assert db.execute("SELECT revision, (SELECT count(*) FROM oms_fact), "
                      "(SELECT count(*) FROM oms_audit) FROM oms_control").fetchone() == (0, 0, 0)
    after = counters.read()
    print("LEGACY_CONTROL OMS", json.dumps([before, after]))
    assert after == dict(before, oms_fact=1, oms_control=1, oms_audit=1)
    with pytest.raises(AssertionError, match="unexpected legacy writes"):
        counters.verify(before, after, {})


def test_legacy_core_rollback(db, account):
    counters = LegacyWrites(db, account.db)
    before = counters.read()
    item = dict(callback="CB-control", route="HK-S", raw=next(core_events("HK-P")), acceptance=None)
    with account.db.transaction(force_rollback=True):
        assert account.send(item, source="OFFLINE_SAMPLE") == "OFFLINE_REJECTED"
        assert account.send(item, source="LOCAL_SIM") == 1
        assert account.step()["code"] == "MISSING_ACCEPTANCE"
    assert account.step()["code"] == "IDLE" and not account.audit()
    assert account.db.execute("SELECT received, applied, hold, (SELECT count(*) FROM core_delivery), "
                              "(SELECT count(*) FROM offline_rejection) FROM core_account").fetchone() == (
        0, 0, None, 0, 0)
    rolled_back = counters.read()
    assert rolled_back == dict(before, offline_rejection=1, core_account=2, core_delivery=1, core_receipt=1)
    # A real permitted freeze cannot hide earlier rolled-back writes to those same tables.
    assert account.send(item, source="LOCAL_SIM") == 1
    assert account.step()["code"] == "MISSING_ACCEPTANCE"
    after = counters.read()
    print("LEGACY_CONTROL CORE", json.dumps([before, rolled_back, after]))
    assert after == dict(rolled_back, core_account=4, core_delivery=2, core_receipt=2)
    with pytest.raises(AssertionError, match="unexpected legacy writes"):
        counters.verify(before, after, counters.allowance("MIMIC"))


def test_sentinel(lab, tmp_path):
    """Positive controls on a separate account. An unchanged endpoint alone is insufficient."""
    t, book = funded(lab("LOST"))
    trace = tmp_path / "trace"
    with profile(trace), ThreadPoolExecutor(1) as pool:
        assert pool.submit(t.open("US-S").dispatch, t.lease["US-S"]).result() == "NOT_READY"
    events = [json.loads(line) for line in trace.read_text().splitlines()]
    assert any(tid != events[0][1] and name.endswith(".dispatch") for _, tid, name in events)
    before = sample(t, book)  # NOT_READY also commits an OMS audit and revision.
    with t.db.transaction(force_rollback=True):
        t.db.execute("UPDATE booking_position SET qty=qty+1 WHERE route='US-C'")
        t.db.execute("UPDATE booking_position SET qty=qty-1 WHERE route='US-C'")
        t.db.execute("UPDATE oms_control SET revision=revision+1")
    after = sample(t, book)
    print("CONTROL", json.dumps(dict(events=events, before=before, after=after)))
    assert before["values"] == after["values"]
    assert after["writes"] - before["writes"] == 3
    assert after["core"]["us_c"] - before["core"]["us_c"] == 2
    child(trace, t.schema, "US-S", "rollback")
    final = sample(t, book)
    print("CHILD_CONTROL", json.dumps(final))
    assert after["values"] == final["values"]
    assert final["writes"] - after["writes"] == 2
    assert final["core"]["usd"] - after["core"]["usd"] == 2


if __name__ == "__main__":
    from pathlib import Path

    with profile(Path(sys.argv[1])):
        worker(Path(sys.argv[2]), sys.argv[3], sys.argv[4])
