"""ADR 0004. Compare static evidence only. No grants, writers or executable orders."""
from copy import deepcopy
from datetime import datetime, timedelta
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
    origin = dict(scope=SCOPE.copy(), ref=stock["oms_request"]["intent_id"],
                  key=stock["oms_request"]["key"], **hashes(stock))
    issue = dict(origin=origin, decision=f"risk/{route}/1", authorization=f"risk/{route}/2",
                 reservation=f"risk/{route}/3", risk_version=stock["risk_version"])
    attempt = dict(issue=digest(issue), id=f"journal/{route}/1", lease=stock["lease"].copy(),
                   claimed_at=stock["clock"],
                   instance=f"sim/{route}", generation="g1", ref=origin["ref"])
    return dict(issue=issue, attempt=attempt,
                consumption=dict(authorization=issue["authorization"], consumed_by=attempt["id"]),
                ticket=digest(attempt), grant_ref=f"source/{route}/grant-digest",
                review_ref=f"source/{route}/review", mapping=origin["ref"])


# A fixed, independent input for each synthetic issuer record. No returned mutable
# row shares a scope or lease with these inputs. Compare complete, typed JSON so
# a blank ID, plan label or recomputed chain cannot replace a pinned reference.
ISSUANCES = frozenset(digest(links(route)) for route in ROUTES)


def reconcile(originals, copies):
    if not all(isinstance(rows, list) and len(rows) == len(ROUTES) for rows in (originals, copies)):
        return "FROZEN"
    fingerprints = list(map(digest, originals))
    if set(fingerprints) != ISSUANCES or fingerprints != list(map(digest, copies)):
        return "FROZEN"
    for row in originals:
        attempt, issue = row["attempt"], row["issue"]
        if (attempt["issue"] != digest(issue) or row["ticket"] != digest(attempt)
                or attempt["ref"] != row["mapping"] or attempt["ref"] != issue["origin"]["ref"]
                or row["consumption"] != dict(authorization=issue["authorization"],
                                              consumed_by=attempt["id"])):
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


def frozen_fills():
    """Separate input to the verifier, independent of either observed journal."""
    for case, checksum in INPUTS["plans"].items():
        yield read(f"join/{case}.json", checksum)
    for route in ROUTES:
        raw = read(f"x1/{route}.fill.json", INPUTS["stocks"][route]["x1_sha256"])
        yield dict(route=route, execution_id=raw["execution_id"], sequence=raw["sequence"],
                   price_minor=raw["price_minor"], qty_delta=raw["qty_delta"])


def before_query(route, fill):
    row = links(route)
    accepted = dict(ticket=row["ticket"], order_id=row["grant_ref"], position=7)
    records = [dict(position=i, kind="MARKER", content=None) for i in range(1, 7)]
    records += [dict(position=7, kind="ACCEPTED", content=accepted),
                dict(position=8, kind="MATCH", content=fill)]
    order = STOCKS[route]["sim02_order_digest_input"]
    if fill["qty_delta"] == order["qty"]:
        records.append(dict(position=9, kind="STATUS", content="FILLED"))
    elif fill.get("scenario") == f"{route}-CANCEL":
        records.append(dict(position=9, kind="STATUS", content="CANCELLED"))
    return records


# Record each first-query prefix before any barrier. This is a static input to
# the exercise. Never recover the prior head by trimming a post-query read.
PREFIXES = {digest(fill): before_query(fill["route"], fill) for fill in frozen_fills()}
REVISION = 3


def journal(route, fill=None):
    # Build a candidate, including deliberately faulty MATCH inputs in negative tests.
    if fill is None:
        fill = read(f"join/{route}-LOST.json", INPUTS["plans"][f"{route}-LOST"])
    records = before_query(route, fill)
    accepted = records[6]["content"]
    status = records[-1]["content"] if records[-1]["kind"] == "STATUS" else "OPEN"
    records.append(dict(position=len(records) + 1, kind="BARRIER", content=REVISION))
    stock = STOCKS[route]
    remaining = stock["sim02_order_digest_input"]["qty"] - fill["qty_delta"]
    cash = stock["cash_minor"] - fill["price_minor"] * fill["qty_delta"]
    values = [[accepted], [[links(route)["mapping"], status, remaining]], [fill], [],
              [[route, fill["qty_delta"]]], [[stock["currency"], cash]], [[stock["currency"], 0]]]
    pages = [dict(stream=s, rows=v, index=0, next=None, prefix=digest(records))
             for s, v in zip(STREAMS, values, strict=True)]
    return dict(records=records, pages=pages, manifest=list(map(digest, pages)),
                acceptance=accepted, head=digest(records), ticket=accepted["ticket"])


def expected_pages(prefix, head):
    # Reproject the seven streams from the frozen input, including empty final pages.
    fill = prefix[7]["content"]
    route = fill["route"]
    stock = STOCKS[route]
    snapshot = json.loads(stock["oms_request"]["quote"])["snapshot"]
    remaining = snapshot["qty"] - fill["qty_delta"]
    status = prefix[8]["content"] if len(prefix) == 9 else "OPEN"
    currency = snapshot["binding"]["currency"]
    balance = stock["cash_minor"] - fill["qty_delta"] * fill["price_minor"]
    rows = dict(outcomes=[prefix[6]["content"]],
                orders=[[stock["oms_request"]["intent_id"], status, remaining]],
                fills=[fill], corrections=[], positions=[[route, fill["qty_delta"]]],
                balances=[[currency, balance]], unsettled=[[currency, 0]])
    return [dict(stream=name, rows=rows[name], index=0, next=None, prefix=head)
            for name in STREAMS]


def inspect_cut(source, before, candidate, earliest_barrier):
    if not isinstance(candidate, dict) or not candidate.get("acceptance"):
        return "MISSING_ACCEPTANCE"
    if not isinstance(source, dict) or not isinstance(before, list) or len(before) < 8:
        return "FROZEN"
    match = before[7]
    if not isinstance(match, dict):
        return "FROZEN"
    prefix = PREFIXES.get(digest(match.get("content")))
    if prefix is None or digest(before[:len(prefix)]) != digest(prefix):
        return "FROZEN"
    accepted = prefix[6]["content"]
    if digest(source.get("acceptance")) != digest(accepted):
        return "FROZEN"
    if digest(candidate["acceptance"]) != digest(accepted):
        return "ACCEPTANCE_MISMATCH"

    # These vectors retry the same recovery revision. A rolled-back read may
    # leave barriers, but no other records, after the pinned economic prefix.
    watermark = len(before) + 1
    if type(earliest_barrier) is not int or not len(prefix) < earliest_barrier <= watermark:
        return "FROZEN"
    barriers = [dict(position=i, kind="BARRIER", content=REVISION)
                for i in range(len(prefix) + 1, watermark + 1)]
    if digest(before[len(prefix):]) != digest(barriers[:-1]):
        return "FROZEN"
    records = prefix + barriers
    head = digest(records)
    pages = expected_pages(prefix, head)
    expected = dict(records=records, pages=pages, manifest=list(map(digest, pages)),
                    acceptance=accepted, head=head, ticket=accepted["ticket"])
    if digest(source) != digest(expected) or digest(candidate) != digest(expected):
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


def compare_execution(seen, projection, source, copy, *, prior=None):
    if not isinstance(projection, dict):
        return "FROZEN"
    body = digest({k: v for k, v in projection.items() if k not in ("event_id", "report_id")})
    # Exact frozen MATCH binds scope, dual keys, trace, reference, all four
    # preimages and economics. X1 has its own deliberately narrow projection.
    prefix = PREFIXES.get(body)
    if prefix is None:
        return "FROZEN"
    before = prefix if prior is None else prior
    proof = inspect_cut(source, before, copy, len(prefix) + 1)
    if proof != "ORDER_ONLY":
        return proof
    if digest(before[:len(prefix)]) != digest(prefix):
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
        if not isinstance(cut, dict) or cut.get("kind") != "ACCOUNT":
            return "FROZEN", released
        route = cut.get("route")
        if (route not in ROUTES or route not in expected or "amount" not in cut
                or digest(cut) != digest(expected[route])):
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
    for route, prior, retained in (("HK-S", [], {}), ("US-S", [hk], {"HK-S": 200000})):
        broken = terminal[route].copy()
        del broken["route"]
        assert releases(prior + [broken, us], terminal) == ("FROZEN", retained)
    for partial in (None, dict(status="CANCELLED"), journal("HK-S"), us,
                    dict(hk, executions=executions[:1]), dict(hk, amount=400000)):
        assert releases([partial], terminal) == ("FROZEN", {})
    assert releases([hk, hk], terminal) == ("PENDING", {"HK-S": 200000})
    assert releases([hk, hk, us, us], terminal) == ("COMPLETE", {"HK-S": 200000, "US-S": 6000})


def recover_at(original, reader, now):
    elapsed = now - datetime.fromisoformat(original["claimed_at"])
    if elapsed >= timedelta(milliseconds=30000):
        return "NEEDS_REVIEW", ()
    if elapsed < timedelta(0):
        return "FROZEN", ()
    identity = ("instance", "generation", "ref")
    if not reader or any(original[k] != reader.get(k) for k in identity):
        return "UNKNOWN", ()
    return "UNKNOWN", (original["ref"],)


def recovery(original, reader, age_ms):
    # Legacy relative-time vectors use the same absolute-clock comparator.
    now = datetime.fromisoformat(original["claimed_at"]) + timedelta(milliseconds=age_ms)
    return recover_at(original, reader, now)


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


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("fault", ["grant_ref", "review_ref", "attempt", "authorization"])
def test_rehashed_broken_original_and_copy(route, fault):
    rows = [links(r) for r in ROUTES]
    row = rows[ROUTES.index(route)]
    if fault == "attempt":
        row["attempt"]["id"] = row["consumption"]["consumed_by"] = None
    elif fault == "authorization":
        row["issue"]["authorization"] = row["consumption"]["authorization"] = None
    else:
        del row[fault]
    row["attempt"]["issue"] = digest(row["issue"])
    row["ticket"] = digest(row["attempt"])
    assert reconcile(rows, deepcopy(rows)) == "FROZEN"


def rehash(cut):
    cut["head"] = digest(cut["records"])
    for page in cut["pages"]:
        page["prefix"] = cut["head"]
    cut["manifest"] = list(map(digest, cut["pages"]))


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("field", ["intent", "reservation_key", "source_scope", "quote_sha256",
                                   "risk_sha256", "oms_sha256", "order_sha256"])
def test_match_from_another_origin_never_claims_key(route, field):
    plan = journal(route)["records"][7]["content"]
    other = journal(ROUTES[ROUTES.index(route) - 1])["records"][7]["content"]
    plan[field] = ["SIMULATOR", "A", "OTHER"] if field == "source_scope" else other[field]
    source = journal(route, plan)
    seen = {}
    assert compare_execution(seen, plan, source, deepcopy(source)) == "FROZEN"
    assert seen == {}


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("fault", ["missing", "crossed"])
def test_x1_broken_grant_cannot_poison_later_replay(route, fault):
    other = ROUTES[ROUTES.index(route) - 1]
    claims = {f["route"]: f for f in frozen_fills() if f["execution_id"] == "X1"}
    bad = journal(route, claims[route])
    if fault == "missing":
        del bad["acceptance"]["order_id"]
    else:
        bad["acceptance"]["order_id"] = links(other)["grant_ref"]
    rehash(bad)
    seen = {}
    assert compare_execution(seen, claims[route], bad, deepcopy(bad)) == "FROZEN"
    assert seen == {}
    for r, expected in [(other, "FIRST"), (other, "REPLAY"), (route, "EXECUTION_CONFLICT")]:
        source = journal(r, claims[r])
        assert compare_execution(seen, claims[r], source, deepcopy(source)) == expected
        assert len(seen) == 1


@pytest.mark.parametrize("case", INPUTS["plans"])
def test_source_and_copy_cannot_agree_away_a_broken_cut(case):
    plan = read(f"join/{case}.json", INPUTS["plans"][case])
    route = plan["route"]
    source = journal(route, plan)
    seen = {(*SCOPE, "prior"): "kept"}
    original = seen.copy()

    def frozen(cut):
        assert compare_execution(seen, plan, cut, deepcopy(cut)) == "FROZEN"
        assert seen == original

    for i in range(len(STREAMS)):
        for field, value in (("index", 1), ("next", 1), ("prefix", "old"),
                             ("rows", [] if i != STREAMS.index("corrections") else ["spurious"])):
            changed = deepcopy(source)
            changed["pages"][i][field] = value
            changed["manifest"] = list(map(digest, changed["pages"]))
            frozen(changed)
    for revision in (0, True, 2, 4):
        changed = deepcopy(source)
        changed["records"][-1]["content"] = revision
        rehash(changed)
        frozen(changed)
    changed = deepcopy(source)
    changed["acceptance"]["order_id"] = links(ROUTES[ROUTES.index(route) - 1])["grant_ref"]
    rehash(changed)
    frozen(changed)

    prior = deepcopy(source["records"])
    assert compare_execution(seen, plan, source, deepcopy(source), prior=prior) == "FROZEN"
    retry = deepcopy(source)
    retry["records"].append(dict(position=len(prior) + 1, kind="BARRIER", content=REVISION))
    rehash(retry)
    frozen(retry)  # two barriers since the initial head
    assert compare_execution(seen, plan, retry, deepcopy(retry), prior=prior) == "FIRST"


@pytest.mark.parametrize("route", ROUTES)
def test_late_call_and_lease_change_do_not_restart_deadline(route):
    claim = links(route)["attempt"]
    start = datetime.fromisoformat(claim["claimed_at"])
    call = start + timedelta(milliseconds=100)
    reader = dict(claim, lease=dict(claim["lease"], epoch=2))
    assert recover_at(claim, reader, start + timedelta(seconds=20)) == ("UNKNOWN", (claim["ref"],))
    for since_call in (29899, 29900, 29999, 30000):
        expected = ("UNKNOWN", (claim["ref"],)) if since_call == 29899 else ("NEEDS_REVIEW", ())
        assert recover_at(claim, reader, call + timedelta(milliseconds=since_call)) == expected
