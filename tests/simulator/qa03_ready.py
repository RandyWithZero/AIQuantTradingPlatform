"""S16 H2 source only. Synthetic binding values, no OMS or T4 verdict."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from multiprocessing import get_context
from shutil import copyfile

import pytest

from backend.simulator.evidence import Config, DOMAIN
from backend.simulator.gateway import Gateway
from backend.simulator.ready import enroll, read_ready
from backend.simulator.source import read_committed
from tests.simulator.conftest import VECTORS
from tests.simulator.test_source import original  # noqa: F401


DATABASE = ("qa", 1, "synthetic-start", "s16", *range(2, 11))
ACCESS = {"venue": (DOMAIN, frozenset({"control"}), "sim1"),
          "oms": (DOMAIN, frozenset({"read"}), "oms")}


def _reference(raw, decision):
    risk = decision["payload"]
    return dict(database=DATABASE, raw=raw, keys=(decision["event_id"], risk["decision_id"],
                                                risk["authorization_id"], risk["reservation_id"]))


@pytest.fixture
def ready(tmp_path, qa):
    # Only the v1 intent and four allocated IDs. No ticket, instance or empty OMS substitute.
    _, order, decision, *_ = json.loads((VECTORS / "chain.json").read_bytes())
    config = Config(**qa["configuration"], instrument_id="SYNTH", venue="LOCAL_SIM",
                    currency="USD", tick_cents=1)
    ref = _reference(json.dumps(order).encode(), decision)
    pin = enroll(tmp_path / "gateway", config, ACCESS.get, "venue", **ref)
    return pin, config, ref


def _read(pin, config, ref):
    return read_ready(pin, config, ACCESS.get, "oms", **ref)


def test_unclaimed_new_connections(ready):
    initial = _read(*ready)
    assert initial.verdict == "OK" and initial.writer is False
    assert initial.calls == initial.submissions == 0
    assert initial.entries.revision == initial.source.revision == 0
    assert initial.entries.tip != initial.source.tip
    for _ in range(3):
        cut = _read(*ready)
        assert cut == initial and cut is not initial
    pin, config, ref = ready
    with pytest.raises(FileExistsError):
        enroll(pin.root, config, ACCESS.get, "venue", **ref)


def test_reference_and_authority(ready):
    pin, config, ref = ready
    with pytest.raises(PermissionError):
        read_ready(pin, config, ACCESS.get, "venue", **ref)
    with pytest.raises(ValueError, match="CONFIG_UNSAFE"):
        _read(pin, replace(config, live_enabled=True), ref)
    for change in (dict(raw=ref["raw"] + b" "), dict(keys=ref["keys"][::-1]),
                   dict(database=("other", *DATABASE[1:]))):
        with pytest.raises(ValueError, match="READY_REFERENCE"):
            _read(pin, config, dict(ref, **change))
    other = enroll(pin.root.parent / "other", config, ACCESS.get, "venue", **ref)
    assert _read(replace(pin, root=other.root), config, ref).verdict == "BLOCKED"


@pytest.mark.parametrize("lane", ["C", "S"])
def test_other_empty_store(ready, lane):
    pin, config, ref = ready
    other = enroll(pin.root.parent / "other", config, ACCESS.get, "venue", **ref)
    relative = "entries/source.db" if lane == "C" else "source.db"
    copyfile(other.root / relative, pin.root / relative)
    cut = _read(pin, config, ref)
    assert cut.verdict == "BLOCKED"
    assert (cut.calls, cut.submissions) == ((None, 0) if lane == "C" else (0, None))


@pytest.mark.parametrize("lane", ["C", "S"])
def test_missing_table_is_unknown(ready, lane):
    pin, config, ref = ready
    directory = pin.root / "entries" if lane == "C" else pin.root
    with closing(sqlite3.connect(directory / "source.db")) as db, db:
        db.execute("DROP TABLE frames")
    cut = _read(pin, config, ref)
    assert cut.verdict == "BLOCKED"
    assert (cut.calls, cut.submissions) == ((None, 0) if lane == "C" else (0, None))


def _exercise(pin, inputs, mode):
    # Separate positive controls use an existing T2 fixture outside the READY scenario.
    t = inputs["origin"].attempt
    gateway = Gateway(**inputs, source_dir=pin, fault="REJECT" if mode == "reject" else None)
    if mode == "denied":
        with pytest.raises(PermissionError):
            gateway.submit("oms", t)
    else:
        first = gateway.submit(t.owner, t)
        assert gateway.submit(t.owner, t) == first


@pytest.mark.parametrize("mode", ["denied", "reject"])
def test_seen_violation_survives_loss(tmp_path, original, mode):
    origin, config = original["origin"], original["config"]
    ref = _reference(origin.intent, json.loads(origin.decision))
    pin = enroll(tmp_path / "gateway", config, ACCESS.get, "venue", **ref)
    child = get_context("spawn").Process(target=_exercise, args=(pin, original, mode))
    child.start()
    child.join(30)
    if child.is_alive():
        child.terminate()
        child.join()
    assert child.exitcode == 0
    cut = _read(pin, config, ref)
    assert cut.writer is True and cut.verdict == "FAIL"
    if mode == "denied":
        assert (cut.calls, cut.submissions) == (1, 0)
        lost = pin.root / "checkpoint.db"
        expected = (1, None)
    else:
        assert (cut.calls, cut.submissions) == (2, 1)
        committed = read_committed(pin.root, config, origin, ACCESS.get, "oms",
                                   origin.attempt.ref, retained=(cut.source,))
        assert json.loads(committed.outcome.response.raw)["payload"]["status"] == "REJECTED"
        lost = pin.root / "entries" / "source.db"
        expected = (None, 1)
    with pytest.raises(ValueError, match="READY_ALREADY_BOUND"):
        Gateway(**original, source_dir=pin)
    lost.rename(lost.with_suffix(".held"))
    current = _read(pin, config, ref)
    assert current.verdict == "FAIL" and (current.calls, current.submissions) == expected
    assert not lost.exists()
