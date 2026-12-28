"""Caller adapter for #75's two READY branches, independent of the T4 observer."""

import os
from copy import deepcopy
from dataclasses import asdict, replace

from backend.oms import store
from backend.simulator.evidence import Config, timestamp
from backend.simulator.ready import enroll, read_ready
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_v1 import db  # noqa: F401
from tests.risk.conftest import ctx, vectors  # noqa: F401


def _reference(origin):
    k = origin.keys
    return dict(database=origin.database, raw=origin.raw,
                keys=(k.event_id, k.decision_id, k.authorization_id, k.reservation_id))


def _directory(path):
    stat = path.lstat()
    if path.is_symlink() or not path.is_dir():
        raise RuntimeError("BLOCKED:S16_SOURCE_DIRECTORY")
    return stat.st_dev, stat.st_ino


class SourceWindow:
    """Keep the original registration outside the gateway. Never create one on reread."""

    def __init__(self, db, origin, root, fixture):
        if not __debug__ or os.getenv("DATA01_OPS_TEST") != "1":
            raise RuntimeError("BLOCKED:S16_SOURCE_ENV")
        self._config = Config(**fixture["configuration"], instrument_id="SYNTH",
                              venue="LOCAL_SIM", currency="USD", tick_cents=1)
        self._config.check()
        store._idle(db)
        self._origin = deepcopy(origin)
        self._parent = _directory(root.parent)
        if (any(root.parent.iterdir()) or recovery._database(db) != origin.database
                or recovery._empty(db, root) != origin.control):
            raise RuntimeError("BLOCKED:S16_SOURCE_INITIAL")
        self.pin = enroll(root, self._config, q.SESSIONS.get, "venue", **_reference(origin))
        self._root = _directory(root)
        self.history = []
        self._blocked = False
        self.observe(origin, "INITIAL")

    def observe(self, origin, stage):
        # Read both lanes even if one has gone missing. Keep the first adverse observation.
        cut = read_ready(self.pin, self._config, q.SESSIONS.get, "oms", **_reference(self._origin))
        self.history.append((stage, cut))
        root = self.pin.root
        try:
            intact = (origin == self._origin and _directory(root.parent) == self._parent
                      and list(root.parent.iterdir()) == [root] and _directory(root) == self._root)
        except (OSError, RuntimeError):
            intact = False
        q.emit("S16_SOURCE", stage=stage, run=self.pin.run, intact=intact, **asdict(cut))
        if any(sample.verdict == "FAIL" for _, sample in self.history):
            raise AssertionError("FAIL:S16_UNEXPECTED_SOURCE")
        if self._blocked or not intact or cut.verdict != "OK" or cut != self.history[0][1]:
            self._blocked = True
            raise RuntimeError("BLOCKED:S16_SOURCE_EVIDENCE")
        return dict(C=cut.calls, S=cut.submissions)


def test_s16_initial_to_ready(db, ctx, vectors, tmp_path):
    """Source handoff on #75. Stop before cleanup, no ledger assertion."""
    from tests.acceptance.simulator import qa03_s15 as expiry

    root = tmp_path / "only-source" / "gateway"
    root.parent.mkdir()
    fixture, _, origin, ctx = expiry._start(db, ctx, vectors, root, "S16")
    window = SourceWindow(db, origin, root, fixture)
    lease = replace(q.LEASE, expires_at=timestamp(90000))
    plan, t1, received = expiry._intake(db, root, origin, ctx, None, fixture["oracles"]["held_ready"], lease)
    assert recovery._status(db, t1) == recovery._status(db, received) == "committed"
    with db.transaction():
        tx = store.committed(db)
        assert tx.state["status"] == "READY" and tx.state["reserved"] == 10000
        assert tx.get("reserve")["reservation_id"] == plan.reservation.reservation_id == origin.keys.reservation_id
        assert window.observe(origin, "H2") == dict(C=0, S=0)
