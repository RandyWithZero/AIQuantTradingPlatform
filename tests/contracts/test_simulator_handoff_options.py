"""Static option index and observation completeness, with no trading adapter."""
from copy import deepcopy
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "contracts/simulator-handoff"
POSITIONS = json.loads((ROOT / "contracts/market-v2/examples.json").read_bytes())
INDEX = json.loads((DATA / "history-index.json").read_bytes())
GRID = json.loads((DATA / "coverage.json").read_bytes())
ROUTES = ("US-C", "US-P", "HK-C", "HK-P")


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def prefix(route, copy):
    """Return the last verified ordinal. Do not sort, fill gaps or skip conflicts."""
    frozen = INDEX[route]
    for key in ("header", "plan_sha256", "file_sha256", "path"):
        if digest(copy.get(key)) != digest(frozen[key]):
            return 0, "STOP"
    cursor = 0
    for row in copy["events"]:
        n = row.get("ordinal")
        if type(n) is not int or not 1 <= n <= min(cursor + 1, len(frozen["events"])):
            return cursor, "STOP"
        if digest(row) != digest(frozen["events"][n - 1]):
            return cursor, "STOP"
        cursor = max(cursor, n)
    return cursor, "COMPLETE" if cursor == len(frozen["events"]) else "PARTIAL"


@pytest.mark.parametrize("route", ROUTES)
def test_bound_index(route):
    assert set(INDEX) == set(ROUTES)
    row = INDEX[route]
    assert row["path"] == f"fixtures/synthetic/option-lifecycle/{route}.json"
    header = row["header"]
    assert header["contract_id"] == route and header["version"] == "option-history-1"
    assert header["source"] == "STATIC_SYNTHETIC"
    assert header["position_sha256"] == digest(POSITIONS[route])
    assert header["calendar_version"] == POSITIONS[route]["binding"]["calendar_version"]
    events = []
    for i, item in enumerate(row["events"]):
        assert item["ordinal"] == i + 1 and item["pointer"] == f"/events/{i}"
        event = item["event"]
        assert event["id"] == f"{route}/{i + 1}"
        if "target" in event:
            assert event["target"] in {e["id"] for e in events}
        events.append(event)
    assert len(events) == (4 if route.endswith("-C") else 9)
    assert digest(dict(header, events=events)) == row["plan_sha256"]
    # Original files are required to establish independent provenance in the full export.
    raw = (ROOT / row["path"]).read_bytes()
    assert sha256(raw).hexdigest() == row["file_sha256"]
    assert digest(json.loads(raw)) == row["plan_sha256"]


@pytest.mark.parametrize("route", ROUTES)
def test_restart_and_replay(route):
    copy = deepcopy(INDEX[route])
    events = copy["events"]
    assert prefix(route, dict(copy, events=events[:2])) == (2, "PARTIAL")
    copy["events"] = events[:2] + events * 3
    assert prefix(route, copy) == (len(events), "COMPLETE")


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("fault", ["offline-history-1", "OFFLINE_SAMPLE", "position", "plan",
                                   "file", "calendar", "foreign", "swap", "gap", "id",
                                   "pointer", "at", "target", "payload", "duplicate_conflict"])
def test_stop_at_first_unverified_event(route, fault):
    copy = deepcopy(INDEX[route])
    events = copy["events"]
    expected = 0
    if fault in ("offline-history-1", "OFFLINE_SAMPLE"):
        copy["header"]["version"] = fault
    elif fault in ("position", "calendar"):
        del copy["header"]["position_sha256" if fault == "position" else "calendar_version"]
    elif fault in ("plan", "file"):
        copy[f"{fault}_sha256"] = "0" * 64
    elif fault == "foreign":
        copy = INDEX[ROUTES[ROUTES.index(route) - 1]]
    else:
        expected = 2
        if fault == "swap":
            events[2], events[3] = events[3], events[2]
        elif fault == "gap":
            del events[2]
        elif fault == "pointer":
            events[2]["pointer"] = "/events/1"
        elif fault == "duplicate_conflict":
            events.insert(2, deepcopy(events[1]))
            events[2]["event"]["qty"] += 1
        elif fault == "payload":
            events[2]["event"]["qty"] += 1
        else:
            del events[2]["event"][fault]
    assert prefix(route, copy) == (expected, "STOP")


# Static audit addresses are closed over the frozen input grid. Only an
# independent reader can attest that an actual audit exists at that address.
AUDIT_INDEX = {f"audit/{route}/{point}": (route, point)
               for route, point in product(ROUTES, GRID["checkpoints"])}


def observation(cell, expected_input=None):
    """Check a standalone locator or bind it to an independently selected input."""
    if cell is None:
        return "NOT RUN"
    if not isinstance(cell, dict) or not isinstance(cell.get("samples"), dict):
        return "UNKNOWN"
    ref = cell.get("audit")
    address = AUDIT_INDEX.get(ref) if type(ref) is str else None
    unknown = address is None or (expected_input is not None and address != expected_input)
    unknown |= set(cell) != {"samples", "coverage", "audit"}
    unknown |= cell.get("coverage") != GRID["coverage"]
    samples = cell["samples"]
    unknown |= set(samples) != set(GRID["metrics"])
    for values in samples.values():
        if not isinstance(values, list):
            unknown = True
            continue
        # A missing field cannot hide an observed change in a different slot.
        unknown |= len(values) != 4
        before, after, attempts, writes = (values[:4] + [None] * 4)[:4]
        if type(before) is not int or type(after) is not int:
            unknown = True
        elif before != after:
            return "NONZERO"
        for counter in (attempts, writes):
            if type(counter) is not int or counter < 0:
                unknown = True
            elif counter > 0:
                return "NONZERO"
    return "UNKNOWN" if unknown else "STATIC_ZERO"


def cell(route="US-C", checkpoint="preview"):
    return dict(samples={k: [0, 0, 0, 0] for k in GRID["metrics"]},
                audit=f"audit/{route}/{checkpoint}", coverage=list(GRID["coverage"]))


def test_coverage_dimensions():
    assert sha256((DATA / "coverage.json").read_bytes()).hexdigest() == (
        "c475882754dba6a9458350e505f52983fae32a07fadd8be494a67b42bfaa24ce")
    assert len(set(product(INDEX, GRID["checkpoints"], GRID["metrics"]))) == 544
    assert observation(None) == "NOT RUN"
    for field in ("samples", "audit", "coverage"):
        trial = cell()
        trial[field] = None
        assert observation(trial) == "UNKNOWN"
        del trial[field]
        assert observation(trial) == "UNKNOWN"
    for domain in GRID["coverage"]:
        trial = cell()
        trial["coverage"].remove(domain)
        assert observation(trial) == "UNKNOWN"


@pytest.mark.parametrize("route,checkpoint", product(ROUTES, GRID["checkpoints"]))
def test_missing_is_not_zero_and_rollback_is_visible(route, checkpoint):
    for metric in GRID["metrics"]:
        trial = cell(route, checkpoint)
        assert observation(trial, (route, checkpoint)) == "STATIC_ZERO"
        del trial["samples"][metric]
        assert observation(trial, (route, checkpoint)) == "UNKNOWN"
        for values, result in [([0, 0, None, 0], "UNKNOWN"), ([0, 0, False, 0], "UNKNOWN"),
                               ([0, 1, 0, 0], "NONZERO"), ([0, 0, 1, 0], "NONZERO"),
                               ([0, 0, 0, 1], "NONZERO")]:
            trial["samples"][metric] = values
            assert observation(trial, (route, checkpoint)) == result


@pytest.mark.parametrize("audits", [None, [], ["REJECT"], ["REJECT", "REJECT"]])
def test_mimic_needs_one_stock_rejection_and_freeze(audits):
    def consistent(records, state, sample):
        return (records == ["REJECT"] and state == "FROZEN"
                and observation(sample, ("US-C", "misroute")) == "STATIC_ZERO")

    sample = cell("US-C", "misroute")
    assert consistent(audits, "FROZEN", sample) == (audits == ["REJECT"])
    assert not consistent(audits, "OPEN", sample)
    sample["samples"]["booking"][3] = 1
    assert not consistent(audits, "FROZEN", sample)


@pytest.mark.parametrize("route,checkpoint", product(ROUTES, GRID["checkpoints"]))
def test_audit_locator_and_mixed_missing_values(route, checkpoint):
    address = (route, checkpoint)
    trial = cell(*address)
    assert observation(trial, address) == "STATIC_ZERO"
    other_route = ROUTES[ROUTES.index(route) - 1]
    other_point = GRID["checkpoints"][GRID["checkpoints"].index(checkpoint) - 1]
    for invalid in ("   ", True, {"ref": None}, "audit/US-C/unknown", trial["audit"] + " ",
                    f"audit/{other_route}/{checkpoint}", f"audit/{route}/{other_point}"):
        assert observation(dict(trial, audit=invalid), address) == "UNKNOWN"
    for metric in GRID["metrics"]:
        for values in ([0, 0, None, 1], [0, 0, 1, None], [0, 1, None, 0], [None, 0, 0, 1],
                       [0, 0, 1], [0, 1], [0, 0, False, 1]):
            trial["samples"][metric] = values
            assert observation(trial, address) == "NONZERO"
            assert observation(dict(trial, audit=None, coverage=[]), address) == "NONZERO"
        trial["samples"][metric] = [0, 0, -1, 0]
        assert observation(trial, address) == "UNKNOWN"
        trial["samples"][metric] = [0, 0, 0, 0]
