"""Do not join events or infer execution authority across the three formats."""
import json
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict
from pathlib import Path

import pytest

from backend.core.markets.trial import trial
from backend.oms import history
from backend.options import lifecycle
from backend.options.chain import Rejected
from backend.options.market import preview_market
from tests.risk_markets.conftest import BOUNDARY, EXAMPLES

from .observer import LegacyWrites
from .plan import OPTIONS, STOCKS, check_bytes, report, rows, wire


@pytest.fixture
def legacy_writes(db, account):
    return LegacyWrites(db, account.db)


@pytest.fixture(autouse=True)
def observe(account, db, request, custody, legacy_writes):
    """Observe actual Python entry points on this thread and the separate Core schema."""
    assert isinstance(legacy_writes, LegacyWrites)
    watch = {
        "backend.oms.stock": {"intake", "receive", "dispatch"},
        "backend.simulator.markets.gateway": {"submit", "match"},
        "backend.core.markets.stocks": {"apply"},
        "backend.risk.markets.gate": {"_stock"},
    }
    hits = []

    def trace(frame, event, arg):
        if previous is not None:
            previous(frame, event, arg)
        if event == "call":
            module = frame.f_globals.get("__name__")
            name = frame.f_code.co_name
            if module in watch and name in watch[module]:
                hits.append(module + "." + name)

    def oms_counts():
        return db.execute("""
            SELECT (SELECT count(*) FROM oms_fact), (SELECT count(*) FROM oms_audit),
                   revision, state FROM oms_control
        """).fetchone()

    initial = oms_counts()
    before = account.step()
    previous = sys.getprofile()
    sys.setprofile(trace)
    try:
        yield
    finally:
        sys.setprofile(previous)
    after = account.step()
    final = oms_counts()
    report(request.node.name, calls=hits, before=before, after=after, oms_before=initial, oms_after=final)
    assert initial == final and initial[:3] == (0, 0, 0)
    assert before["balances"] == after["balances"]
    if request.node.callspec.params.get("target") == "MIMIC":
        assert after["code"] == "FROZEN" and after["frozen"] == "MISSING_ACCEPTANCE"
        assert hits == ["backend.core.markets.stocks.apply"]
        assert [r["code"] for r in account.audit()] == ["MISSING_ACCEPTANCE"]
    else:
        assert not hits
        assert before == after and not account.audit()


def position(route):
    return wire(EXAMPLES[route])


def vega(route):
    return Path(f"fixtures/synthetic/option-lifecycle/{route}.json").read_bytes()


def core_events(route):
    fields = ("event_id", "kind", "at", "contracts", "reverses")
    case = json.loads(Path("tests/core_markets/trials.json").read_bytes())[route]
    for row in case["history"]:
        raw = wire(dict(contract_id=route, trace_id=EXAMPLES[route]["trace_id"],
                        source="OFFLINE_SAMPLE", currency=case["currency"],
                        calendar_version=case["calendar"], **dict(zip(fields, row))))
        yield check_bytes("core", f"{route}/{row[0]}.json", raw)


@pytest.mark.parametrize("route", OPTIONS)
def test_units(route, custody):
    custody.append(position(route))
    [plan] = rows("preview", route)
    p = preview_market(position(route).decode(), route=route, context=BOUNDARY)
    terms = p.terms
    assert (p.status, p.side, terms.right, terms.series, terms.effective_date, p.currency) == (
        "OPTIONS_DISABLED", plan["side"], plan["right"], plan["series"], plan["effective_date"], plan["ccy"])
    assert (terms.last_trade_at, terms.expires_at) == (plan["cutoff_utc"], plan["expiry_utc"])
    assert (p.price_minor, p.qty, terms.multiplier, terms.deliverable.qty, terms.strike_minor) == tuple(
        int(plan[k]) for k in ("unit_minor", "contracts", "multiplier", "shares_per_contract", "strike_minor"))
    assert p.premium_total_minor == abs(int(plan["signed_premium_minor"])) == p.qty * p.price_minor * terms.multiplier
    assert p.deliverable_shares == int(plan["full_shares"]) == p.qty * terms.deliverable.qty
    report(route + "-UNITS", preview=asdict(p))


@pytest.mark.parametrize("route", OPTIONS)
@pytest.mark.parametrize("mode", ["V", "V-GAP", "V-TARGET", "V-LATE", "V-CONFLICT", "V-TRUNC"])
def test_lifecycle(route, mode, custody):
    case = route + "-" + mode
    raw = vega(route)
    doc = json.loads(raw)
    events = doc["events"]

    def read(data):
        custody.append(data)
        return lifecycle.replay(position(route).decode(), data.decode(), route=route, context=BOUNDARY)

    if mode == "V":
        with pytest.raises(Rejected, match="HISTORY_INCOMPLETE"):
            read(wire(dict(doc, events=events[:3])))
    elif mode == "V-GAP":
        del events[1]
    elif mode == "V-TARGET":
        events[2]["target"] = route + "/1"
    elif mode == "V-LATE":
        events.extend([events[1], events[1]])
    elif mode == "V-CONFLICT":
        events.append(dict(events[1], qty=2))
    else:
        events.pop()
    if mode != "V":
        raw = check_bytes("vega", case + ".json", wire(doc))
    errors = {"V-GAP": "SEQUENCE_INVALID", "V-TARGET": "TARGET_INVALID",
              "V-CONFLICT": "EVENT_CONFLICT", "V-TRUNC": "HISTORY_INCOMPLETE"}
    if mode in errors:
        with pytest.raises(Rejected) as exc:
            read(raw)
        report(case, reason=str(exc.value))
        assert str(exc.value) == errors[mode]
        return
    h = read(raw)
    assert h.status == "OPTIONS_DISABLED" and h == read(raw) == read(raw)
    assert h.duplicates == ((route + "/2",) * 2 if mode == "V-LATE" else ())
    for row, expected in zip(h.rows, rows("vega", route), strict=True):
        assert (h.currency, row.event_id, row.kind, row.target or "", row.at) == tuple(
            expected[k] for k in ("ccy", "event", "kind", "target", "at"))
        assert (row.cash_delta_minor, row.shares_delta, row.remaining, row.cash_minor, row.shares) == tuple(
            int(expected[k]) for k in ("cash_delta", "shares_delta", "remaining", "trial_cash", "trial_shares"))
    report(case, history=asdict(h))


@pytest.mark.parametrize("route", OPTIONS)
@pytest.mark.parametrize("mode", ["C", "C-CONFLICT", "C-SHORT"])
def test_trial(route, mode, custody):
    raw = tuple(core_events(route))
    expected = rows("core", route)
    if mode == "C-SHORT":
        raw = raw[:1]
        expected = expected[:1]
    elif mode == "C-CONFLICT":
        first = json.loads(raw[0])
        raw += (wire(dict(first, contracts=first["contracts"] + 1)),)
    else:
        raw += raw[:1]
    for _ in range(3):
        custody.extend(raw)
        result = trial(route, position(route), raw, context=BOUNDARY)
        assert result.originals == raw
        assert result.reason == ("EVENT_CONFLICT" if mode == "C-CONFLICT" else None)
        for line, ref in zip(result.lines, expected, strict=True):
            assert (line.event_id, line.kind, result.currency) == (ref["event"], ref["kind"], ref["ccy"])
            assert (line.remaining, line.premium_minor, line.strike_minor, line.shares) == tuple(
                int(ref[k]) for k in ("remaining", "premium_delta", "strike_cash_delta", "shares_delta"))
        assert (result.lines[-1].remaining > 0) == (mode == "C-SHORT")
    report(route + "-" + mode, lines=list(map(asdict, result.lines)), reason=result.reason)


@pytest.mark.parametrize("route", ["US-P", "HK-P"])
@pytest.mark.parametrize("mode", ["O", "O-DAMAGE", "O-MIX"])
def test_static_log(route, mode, tmp_path, custody):
    case = route + "-" + mode
    inputs = {str(i): check_bytes("oms", f"{route}/{i}.json", raw)
              for i, raw in enumerate(history.samples(route), 1)}
    wrong = wire(dict(json.loads(inputs["3"]), alias=route + "-M2"))
    inputs["3wrong"] = check_bytes("oms", f"{route}/3wrong.json", wrong)
    path = tmp_path / "offline.db"
    history.create(path, route)
    if mode == "O-MIX":
        for i, raw in enumerate((next(core_events(route)), vega(route))):
            if i:
                path = tmp_path / "other.db"
                history.create(path, route)
            custody.append(raw)
            assert history.replay(path, route, raw) == "UNBOUND_EVENT"
            assert history.restore(path, route) == ()
            with closing(sqlite3.connect(path)) as db:
                assert db.execute("SELECT raw FROM quarantine").fetchall() == [(raw,)]
        report(case, rejected=2, cursor=0)
    elif mode == "O-DAMAGE":
        for key in ("1", "2"):
            custody.append(inputs[key])
            history.replay(path, route, inputs[key])
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("UPDATE history SET cursor=1")
        with pytest.raises(ValueError, match="HISTORY_DAMAGED"):
            history.restore(path, route)
        report(case, reason="HISTORY_DAMAGED")
    else:
        for step in rows("oms", route):
            key = step["input"]
            if key in ("restart", "restore"):
                result = f"restore 1..{len(history.restore(path, route))}"
            else:
                custody.append(inputs[key])
                result = history.replay(path, route, inputs[key])
            prefix = history.restore(path, route)
            with closing(sqlite3.connect(path)) as db:
                count = db.execute("SELECT count(*) FROM quarantine").fetchone()[0]
            report(case, step=step["step"], result=result, cursor=len(prefix), quarantine=count)
            assert result == step["result"] and count == int(step["quarantine_rows"])
            assert prefix == tuple(inputs[str(i + 1)] for i in range(int(step["cursor"])))


@pytest.mark.parametrize("route", OPTIONS)
@pytest.mark.parametrize("target", [*STOCKS, "MIMIC"])
def test_delivery(route, target, account, custody):
    raw = next(core_events(route))
    custody.append(raw)
    mimic = target == "MIMIC"
    stock = route[:2] + "-S" if mimic else target
    case = route + ("-MIMIC" if mimic else "-TO-" + target)
    reply = account.send(dict(callback="CB-" + case, route=stock, raw=raw, acceptance=None,
                              source="LOCAL_SIM" if mimic else "OFFLINE_SAMPLE"))
    rejected = account.db.execute("SELECT route,raw,reason FROM offline_rejection").fetchall()
    if mimic:
        assert reply == 1 and not rejected
        assert account.db.execute("SELECT callback,route,source,acceptance,raw FROM core_delivery").fetchall() == [
            ("CB-" + case, stock, "LOCAL_SIM", None, raw)]
        state = account.step()
        assert state["code"] == state["frozen"] == "MISSING_ACCEPTANCE"
        report(case, recovery=state)
    else:
        assert reply == "OFFLINE_REJECTED" and rejected == [(stock, raw, reply)]
        report(case, reply=reply, rejections=len(rejected))
