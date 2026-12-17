"""ADR 0004. Compare static evidence only. No grants, writers or executable orders."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2] / "contracts"
DATA = ROOT / "simulator-handoff"
SCOPE = ["SIMULATOR", "A", "LOCAL_SIM"]
ROUTES = ("US-S", "HK-S")
STREAMS = ("outcomes", "orders", "fills", "corrections", "positions", "balances", "unsettled")


def digest(obj):
    return sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def read(name, expected):
    raw = (DATA / name).read_bytes()
    assert sha256(raw).hexdigest() == expected
    return json.loads(raw)


INPUTS = read("inputs.json", "46de34de4d8abfe4323630efb249dfe2b8d7b4c10186e859e02b6ca0533e0ace")
STOCKS = {r: read(f"stock/{r}.json", INPUTS["stocks"][r]["stock_sha256"]) for r in ROUTES}


def test_frozen_domain_and_original_execution_ids():
    assert INPUTS["evidence_version"] == "1.0.0"
    assert [INPUTS[k] for k in ("environment", "account_id", "source")] == SCOPE
    assert INPUTS["live_enabled"] is INPUTS["allow_options"] is False
    ids = set()
    for scenario in ("FULL", "LOST", "CANCEL"):
        for route in ROUTES:
            case = f"{route}-{scenario}"
            plan = read(f"join/{case}.json", INPUTS["plans"][case])
            stock = STOCKS[route]
            assert plan["source_scope"] == SCOPE and plan["scenario"] == case
            assert plan["route"] == route and plan["trace"] == stock["trace_id"]
            assert plan["market_ref"] == stock["market_ref"]
            assert plan["intent"] == stock["oms_request"]["intent_id"]
            assert plan["reservation_key"] == stock["oms_request"]["key"]
            assert plan["sequence"] == (3 if scenario == "CANCEL" else 2)
            assert plan["fee_minor"] == 0
            assert plan["execution_id"] == f"QA02-{case}-01"
            ids.add(plan["execution_id"])
            assert hashes(stock) == {key: plan[key] for key in hashes(stock)}
    assert len(INPUTS["plans"]) == len(ids) == 6


def hashes(stock):
    oms = stock["oms_request"]
    return dict(quote_sha256=sha256(oms["quote"].encode()).hexdigest(),
                risk_sha256=digest(stock["risk_digest_input"]), oms_sha256=digest(oms),
                order_sha256=digest(stock["sim02_order_digest_input"]))


@pytest.mark.parametrize("route", ROUTES)
def test_four_distinct_preimages(route):
    stock = STOCKS[route]
    frozen = INPUTS["stocks"][route]
    oms = stock["oms_request"]
    quote = json.loads(oms["quote"])
    snap = quote["snapshot"]
    q = frozen["quote_sha256"]
    assert stock["order_evidence"] is None
    assert quote["snapshot_id"] == frozen["joined_quote"]
    assert quote["adjustment_version"] == "raw-v1" and snap["side"] == "BUY"
    assert snap["contract_id"] == oms["route"] == route
    assert snap["trace_id"] == stock["trace_id"]
    assert len(snap["stages"]) == 6 and set(snap["stages"].values()) == {frozen["market_ref"]}
    assert stock["risk_digest_input"] == [
        oms["key"], oms["intent_id"], "run", "v2", oms["expires_at"], q, q]
    assert stock["sim02_order_digest_input"] == dict(
        environment="SIMULATOR", account_id="A", instruction="BUY_LIMIT_DAY",
        ref=oms["intent_id"], route=route, raw=q, qty=snap["qty"], lots=snap["lots"],
        price_minor=snap["price_minor"])
    assert hashes(stock) == dict(quote_sha256=q, risk_sha256=frozen["risk_sha256"],
                                 oms_sha256=frozen["oms_sha256"],
                                 order_sha256=frozen["gateway_order_sha256"])
    assert len(set(hashes(stock).values())) == 4


def links(route):
    # Opaque record locators in a disjoint test namespace, never an Approval or Grant.
    stock = STOCKS[route]
    origin = dict(scope=SCOPE, ref=stock["oms_request"]["intent_id"],
                  key=stock["oms_request"]["key"], **hashes(stock))
    issue = dict(origin=origin, decision=f"risk/{route}/1", authorization=f"risk/{route}/2",
                 reservation=f"risk/{route}/3", risk_version=stock["risk_version"])
    attempt = dict(issue=digest(issue), id=f"journal/{route}/1", lease=stock["lease"],
                   instance=f"sim/{route}", generation="g1", ref=origin["ref"])
    return dict(issue=issue, attempt=attempt,
                consumption=dict(authorization=issue["authorization"], consumed_by=attempt["id"]),
                ticket=digest(attempt), grant_ref=f"source/{route}/grant-digest",
                review_ref=f"source/{route}/review", mapping=origin["ref"])


def reconcile(originals, copies):
    # Exactly two originals per group. Replays can only repeat the *whole* association.
    if len(originals) != 2 or len(copies) != 2:
        return "FROZEN"
    for field in ("authorization", "reservation", "decision"):
        if len({row["issue"][field] for row in originals}) != 2:
            return "FROZEN"
    if len({row["attempt"]["id"] for row in originals}) != 2:
        return "FROZEN"
    for row, copy in zip(originals, copies):
        a, issue = row["attempt"], row["issue"]
        if (digest(row) != digest(copy) or a["issue"] != digest(issue)
                or row["ticket"] != digest(a) or a["ref"] != row["mapping"]
                or a["ref"] != issue["origin"]["ref"] or issue["origin"]["scope"] != SCOPE
                or row["consumption"] != dict(authorization=issue["authorization"],
                                              consumed_by=a["id"])):
            return "FROZEN"
    return "CONSISTENT"


@pytest.mark.parametrize("path", [
    "issue.origin.quote_sha256", "issue.origin.risk_sha256", "issue.origin.oms_sha256",
    "issue.origin.order_sha256", "issue.origin.scope", "issue.origin.key", "issue.origin.ref",
    "issue.authorization", "issue.decision", "issue.reservation", "issue.risk_version",
    "attempt.id", "attempt.lease", "attempt.instance", "attempt.generation", "consumption",
    "consumption.consumed_by", "ticket", "mapping", "grant_ref", "review_ref",
])
def test_wrong_or_missing_link(path):
    original = [links(r) for r in ROUTES]
    copies = deepcopy(original)
    assert reconcile(original, copies) == "CONSISTENT"
    target = copies[0]
    *parents, field = path.split(".")
    for key in parents:
        target = target[key]
    target[field] = "A-US-S"  # plan label cannot replace a record
    assert reconcile(original, copies) == "FROZEN"
    del target[field]
    assert reconcile(original, copies) == "FROZEN"


def test_duplicate_or_inconsistent_original():
    rows = [links(r) for r in ROUTES]
    assert reconcile(rows[:1] * 2, rows[:1] * 2) == "FROZEN"
    rows[0]["consumption"]["consumed_by"] = rows[1]["attempt"]["id"]
    assert reconcile(rows, deepcopy(rows)) == "FROZEN"


def journal(route, fill=None):
    # Static projection of a single-order prefix. ACK.sequence never determines log position.
    row = links(route)
    accepted = dict(ticket=row["ticket"], order_id=row["grant_ref"], position=7)
    if fill is None:
        fill = read(f"join/{route}-LOST.json", INPUTS["plans"][f"{route}-LOST"])
    records = [dict(position=i, kind="MARKER", content=None) for i in range(1, 7)]
    records += [dict(position=7, kind="ACCEPTED", content=accepted),
                dict(position=8, kind="MATCH", content=fill)]
    stock = STOCKS[route]
    remaining = stock["sim02_order_digest_input"]["qty"] - fill["qty_delta"]
    cash = stock["cash_minor"] - fill["price_minor"] * fill["qty_delta"]
    cancelled = fill.get("scenario", "").endswith("-CANCEL")
    status = "FILLED" if remaining == 0 else "CANCELLED" if cancelled else "OPEN"
    if status != "OPEN":
        records.append(dict(position=9, kind="STATUS", content=status))
    records.append(dict(position=len(records) + 1, kind="BARRIER", content=3))
    values = [[accepted], [[row["mapping"], status, remaining]], [fill], [],
              [[route, fill["qty_delta"]]], [[stock["currency"], cash]], [[stock["currency"], 0]]]
    pages = [dict(stream=s, rows=v, index=0, next=None, prefix=digest(records))
             for s, v in zip(STREAMS, values, strict=True)]
    return dict(records=records, pages=pages, manifest=list(map(digest, pages)),
                acceptance=accepted, head=digest(records), ticket=row["ticket"])


def inspect_cut(source, before, candidate, earliest_barrier):
    if not candidate or not candidate.get("acceptance"):
        return "MISSING_ACCEPTANCE"
    if candidate["acceptance"] != source["records"][6]["content"]:
        return "ACCEPTANCE_MISMATCH"
    if set(candidate) != set(source) or not candidate.get("records") or not candidate.get("pages"):
        return "FROZEN"
    records = candidate["records"]
    if (len(records) != len(before) + 1 or records[:-1] != before
            or records[-1]["kind"] != "BARRIER" or candidate["head"] != digest(records)
            or [r["position"] for r in records] != list(range(1, len(records) + 1))
            or any(r["kind"] != "MARKER" or r["content"] is not None for r in records[:6])
            or records[6]["kind"] != "ACCEPTED" or candidate["acceptance"]["position"] != 7
            or candidate["acceptance"]["ticket"] != candidate["ticket"]
            or not any(r["kind"] == "MATCH" and r["position"] < earliest_barrier for r in records)
            or [p["stream"] for p in candidate["pages"]] != list(STREAMS)
            or any(p["next"] is not None for p in candidate["pages"])
            or candidate["manifest"] != list(map(digest, candidate["pages"]))
            or digest(source) != digest(candidate)):
        return "FROZEN"
    return "ORDER_ONLY"


@pytest.mark.parametrize("route", ROUTES)
def test_fresh_order_cut(route):
    source = journal(route)
    prefix = source["records"][:-1]
    assert inspect_cut(source, prefix, deepcopy(source), 9) == "ORDER_ONLY"
    assert inspect_cut(source, source["records"], source, 9) == "FROZEN"  # rollback
    altered = deepcopy(source)
    altered["records"][0]["kind"] = "ACK"
    altered["head"] = digest(altered["records"])
    assert inspect_cut(altered, altered["records"][:-1], altered, 9) == "FROZEN"
    assert inspect_cut(source, prefix, source, 7) == "FROZEN"  # hint covered too early
    assert inspect_cut(source, prefix, dict(source, acceptance=None), 9) == "MISSING_ACCEPTANCE"
    for wrong in (dict(sequence=1), dict(source["acceptance"], position=1),
                  dict(source["acceptance"], order_id=f"O-{route}")):
        assert inspect_cut(source, prefix, dict(source, acceptance=wrong), 9) == "ACCEPTANCE_MISMATCH"
    for field in ("ticket", "manifest", "head", "pages", "records"):
        assert inspect_cut(source, prefix, dict(source, **{field: None}), 9) == "FROZEN"


@pytest.mark.parametrize("stream", STREAMS)
@pytest.mark.parametrize("fault", ["missing", "open", "changed"])
def test_even_rehashed_pages_need_current_source(stream, fault):
    source = journal("HK-S")
    copy = deepcopy(source)
    i = STREAMS.index(stream)
    if fault == "missing":
        copy["pages"].pop(i)
    elif fault == "open":
        copy["pages"][i]["next"] = 1
    else:
        copy["pages"][i]["rows"] = ["substitute"]
    copy["manifest"] = list(map(digest, copy["pages"]))
    assert inspect_cut(source, source["records"][:-1], copy, 9) == "FROZEN"


def compare_execution(seen, projection, source, copy):
    proof = inspect_cut(source, source["records"][:-1], copy, len(source["records"]))
    if proof != "ORDER_ONLY":
        return proof
    body = digest({k: v for k, v in projection.items() if k not in ("event_id", "report_id")})
    if (source["ticket"] != links(projection["route"])["ticket"]
            or body != digest(source["records"][7]["content"])):
        return "FROZEN"
    key = (*SCOPE, projection["execution_id"])
    if key in seen:
        return "REPLAY" if seen[key] == body else "EXECUTION_CONFLICT"
    seen[key] = body
    return "FIRST"


@pytest.mark.parametrize("routes", [ROUTES, ROUTES[::-1]])
def test_x1_across_markets_in_one_scope(routes):
    seen = {}
    for index, route in enumerate(routes):
        raw = read(f"x1/{route}.fill.json", INPUTS["stocks"][route]["x1_sha256"])
        assert raw["source"] == "SIM-02" and raw["contract_id"] == route
        assert raw["execution_id"] == "X1"
        # Retain only X, quantity, price and sequence from the two separate experiments.
        projection = {k: raw[k] for k in ("execution_id", "qty_delta", "price_minor", "sequence")}
        projection.update(route=route, event_id="E-" + route, report_id="M-" + route)
        # A separate symbolic order cut of this projection, never the raw SIM-02 ACK.
        economic = {k: v for k, v in projection.items() if k not in ("event_id", "report_id")}
        source = journal(route, economic)
        for bad, reason in [(None, "MISSING_ACCEPTANCE"), (dict(sequence=1), "ACCEPTANCE_MISMATCH")]:
            copy = dict(source, acceptance=bad)
            assert compare_execution(seen, projection, source, copy) == reason
            assert len(seen) == index
        # Isolated key comparison only. No claim that the #14 sources share an acceptance.
        copy = deepcopy(source)
        changed = dict(projection, price_minor=projection["price_minor"] + 1)
        assert compare_execution(seen, changed, source, copy) == "FROZEN"
        before = seen.copy()
        expected = "EXECUTION_CONFLICT" if index else "FIRST"
        assert compare_execution(seen, projection, source, copy) == expected
        if index:
            assert seen == before
        else:
            for suffix in ("", "-D"):
                alias = dict(projection, event_id="E-" + route + suffix, report_id="M-" + route + suffix)
                assert compare_execution(seen, alias, source, copy) == "REPLAY"
    assert list(seen) == [(*SCOPE, "X1")]


@pytest.mark.parametrize("scenario", ["FULL", "LOST", "CANCEL"])
def test_two_orders_shared_account(scenario):
    associations = [links(route) for route in ROUTES]
    submissions, executions, cash, holds = set(), {}, {}, {}
    for _ in range(3):
        assert reconcile(associations, deepcopy(associations)) == "CONSISTENT"
        for row in associations:
            submissions.add((row["consumption"]["consumed_by"], row["ticket"]))
    assert len(submissions) == 2
    for route in ROUTES:
        key = f"{route}-{scenario}"
        plan = read(f"join/{key}.json", INPUTS["plans"][key])
        stock = STOCKS[route]
        order = stock["sim02_order_digest_input"]
        currency = stock["currency"]
        cash[currency] = stock["cash_minor"]
        holds[currency] = order["qty"] * order["price_minor"]
        source = journal(route, plan)
        copy = deepcopy(source)
        for suffix, expected in (("", "FIRST"), ("", "REPLAY"), ("-D", "REPLAY")):
            alias = dict(plan, event_id="E-" + key + suffix, report_id="M-" + key + suffix)
            outcome = compare_execution(executions, alias, source, copy)
            assert outcome == expected
            if outcome == "FIRST":
                cash[currency] -= plan["qty_delta"] * plan["price_minor"]
                holds[currency] -= plan["qty_delta"] * order["price_minor"]
    assert len(executions) == 2
    if scenario == "FULL":
        assert cash == {"USD": 90000, "HKD": 600000} and holds == {"USD": 0, "HKD": 0}
    else:
        assert cash == {"USD": 96004, "HKD": 800500} and holds == {"USD": 6000, "HKD": 200000}
        assert 100000 - 4 * 995 - cash["USD"] == 16


def check_intakes(requests):
    by_key, by_id = {}, {}
    results = []
    for request in requests:
        key, intent = request["key"], request["intent_id"]
        fingerprint = digest(request)
        if key not in by_key and intent not in by_id:
            by_key[key] = by_id[intent] = fingerprint
            results.append("FIRST")
        elif by_key.get(key) == by_id.get(intent) == fingerprint:
            results.append("REPLAY")
        else:
            results.append("CONFLICT")
    return results


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("field", ["key", "intent_id", "quote", "expires_at"])
def test_dual_key_replay(route, field):
    request = STOCKS[route]["oms_request"]
    changed = dict(request, **{field: request[field] + " "})
    assert check_intakes([request, request, changed, request]) == [
        "FIRST", "REPLAY", "CONFLICT", "REPLAY"]


def releases(cuts, expected):
    released = {}
    for cut in cuts:
        if not cut or cut.get("kind") != "ACCOUNT":
            return "FROZEN", released
        route = cut["route"]
        if route not in expected or digest(cut) != digest(expected[route]):
            return "FROZEN", released
        if route not in released:
            if route != list(expected)[len(released)]:
                return "FROZEN", released
            released[route] = cut["amount"]
    return "COMPLETE" if released.keys() == expected.keys() else "PENDING", released


def test_status_and_order_cut_cannot_release():
    executions = [f"QA02-{r}-CANCEL-01" for r in ROUTES]
    common = dict(kind="ACCOUNT", scope=SCOPE, status="CANCELLED", executions=executions,
                  cash={"USD": 96004, "HKD": 800500}, shares={"US-S": 4, "HK-S": 100})
    hk = dict(common, route="HK-S", amount=200000, held={"USD": 6000, "HKD": 0})
    us = dict(common, route="US-S", amount=6000, held={"USD": 0, "HKD": 0})
    terminal = {"HK-S": hk, "US-S": us}
    for partial in (None, dict(status="CANCELLED"), journal("HK-S"), us,
                    dict(hk, executions=executions[:1]), dict(hk, amount=400000)):
        assert releases([partial], terminal) == ("FROZEN", {})
    assert releases([hk, hk], terminal) == ("PENDING", {"HK-S": 200000})
    assert releases([hk, hk, us, us], terminal) == ("COMPLETE", {"HK-S": 200000, "US-S": 6000})


def recovery(original, reader, age_ms):
    # Age is measured from the immutable claim, even if the current lease changed.
    identity = ("instance", "generation", "ref")
    if not reader or any(original[k] != reader.get(k) for k in identity):
        return "NEEDS_REVIEW" if age_ms >= 30000 else "UNKNOWN", ()
    return ("NEEDS_REVIEW", ()) if age_ms >= 30000 else ("UNKNOWN", (original["ref"],))


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("field", ["instance", "generation", "ref"])
def test_no_read_of_substitute_or_extension_by_new_lease(route, field):
    claim = links(route)["attempt"]
    reader = dict(claim, lease=dict(claim["lease"], epoch=2))
    wrong = dict(reader, **{field: "substitute"})
    for age in (20000, 29999):
        assert recovery(claim, wrong, age) == ("UNKNOWN", ())
        assert recovery(claim, reader, age) == ("UNKNOWN", (claim["ref"],))
    for source in (reader, wrong, None):
        assert recovery(claim, source, 30000) == ("NEEDS_REVIEW", ())
