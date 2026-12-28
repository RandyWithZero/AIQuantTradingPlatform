"""Explicit offline S14 source nodes. No OMS release or ledger stand-ins."""

import json
from contextlib import closing
from dataclasses import asdict, replace
from multiprocessing import get_context
from shutil import copytree
import sqlite3

import pytest

from backend.core.contracts import digest
from backend.simulator.gap import GapGateway, read_gap
from backend.simulator.gateway import Gateway
from backend.simulator.proof import project
from backend.simulator.source import read_committed
from tests.simulator.test_source import original  # noqa: F401


def _read(root, inputs, *retained, **kwargs):
    origin = inputs["origin"]
    return read_gap(root, inputs["config"], origin, inputs["resolve"], "oms", origin.attempt.ref,
                    retained=retained, **kwargs)


def _physical(root):
    # Inspect every persisted frame without the projection or the gateway.
    uri = (root / "source.db").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return [(rev, json.loads(body)) for rev, body in
                db.execute("SELECT rev,body FROM frames ORDER BY rev")]


def _pending(root, inputs):
    gw = GapGateway(**inputs, source_dir=root)
    t = inputs["origin"].attempt
    gw.preflight(t.owner, t)
    with pytest.raises(TimeoutError, match="^UNKNOWN$"):
        gw.submit(t.owner, t)
    pending = _read(root, inputs)
    p, = pending.commits
    assert p.phase == "PENDING" and p.attempt == t and p.pending_id == p.commit_id
    assert pending.checkpoint.revision == 1 and pending.records == pending.callbacks == ()
    assert [body["phase"] for _, body in _physical(root)] == ["PENDING"]
    assert gw.lookup("oms", t.ref) is pending.outcome is None
    assert gw.fence_reason("oms") == "UNKNOWN"
    with pytest.raises(ValueError, match="SOURCE_UNDECIDED"):
        _ = pending.acceptances
    with pytest.raises(ValueError, match="FENCED"):
        gw.preflight(t.owner, t)
    return gw, t, pending


def _seal(root, inputs):
    gw, t, pending = _pending(root, inputs)
    result = gw.seal("recover", t, revision=4, pending=pending.checkpoint)
    old = _read(root, inputs, pending.checkpoint)
    assert old.checkpoint.revision == 2 and old.commits[:1] == pending.commits
    assert old.outcome == result == gw.lookup("oms", t.ref)
    assert result.state == "SEALED_UNACCEPTED" and result.ref == t.ref and result.position == 2
    assert result.order_id is result.response is None and old.acceptances == 0 and old.callbacks == ()
    assert old.records == old.commits[1].rows
    assert [row["position"] for row in old.records] == [2, 3]
    assert [(n, [r["position"] for r in c["rows"]]) for n, c in _physical(root)] == [(1, []), (2, [2, 3])]
    proof = gw.query("oms", t.ref, 4)
    assert proof == old.snapshot() and proof.watermark == 0 and proof.pages == []
    assert not gw.complete("oms", t.ref, proof, 4)
    assert _read(root, inputs, old.checkpoint) == old
    return gw, t, pending, old


def _finish(root, inputs, output):
    with output:
        gw, t, pending, old = _seal(root, inputs)
        gw.commit_marker("venue", t, sealed=old.checkpoint)
        # Reread by physical cut; no transport omissions or reconstructed markers.
        assert _read(root, inputs, old.checkpoint, as_of=old.checkpoint) == old
        new = _read(root, inputs, old.checkpoint)
        assert new.commits[:2] == old.commits and new.records[1:] == old.records
        assert not gw.complete("oms", t.ref, old.snapshot(), 4)
        full = new.snapshot()
        assert full == gw.query("oms", t.ref, 4) == gw.reread("oms", t.ref, 3)
        assert gw.complete("oms", t.ref, full, 4) and not gw.complete("oms", t.ref, full, 5)
        assert not gw.complete("oms", t.ref, replace(full, pages=full.pages[:-1]), 4)
        assert gw.counters("oms") == dict(C=1, S=0, calls=("UNKNOWN",))
        assert _read(root, inputs, new.checkpoint) == new
        output.send((pending.checkpoint, old.checkpoint, new.checkpoint))


def test_s14_independent_cuts_after_exit(tmp_path, original, qa):
    case, = (s for s in qa["scenarios"] if s["id"] == "S14")
    branch, = (v for v in case["variants"] if v["branch"] == "sealed_unaccepted")
    root = tmp_path / "gap"
    ctx = get_context("spawn")
    rx, tx = ctx.Pipe(duplex=False)
    writer = ctx.Process(target=_finish, args=(root, original, tx))
    writer.start()
    tx.close()
    try:
        with rx:
            assert rx.poll(30)
            first, before, latest = rx.recv()
        writer.join(30)
        assert writer.exitcode == 0
    finally:
        if writer.is_alive():
            writer.terminate()
            writer.join()

    pending = _read(root, original, latest, as_of=first)
    old = _read(root, original, latest, as_of=before)
    new = _read(root, original, latest)
    assert (first.revision, before.revision, latest.revision) == (1, 2, 3)
    p, seal, late = new.commits
    assert (p.phase, seal.phase, late.phase) == ("PENDING", "SEALED_UNACCEPTED", "LATE_MARKER")
    assert pending.commits == (p,) and old.commits == (p, seal)
    assert len({c.commit_id for c in new.commits}) == 3
    assert all(c.pending_id == p.commit_id and c.attempt == original["origin"].attempt for c in new.commits)
    frames = _physical(root)
    assert [n for n, _ in frames] == [1, 2, 3]
    assert [c for _, c in frames] == json.loads(json.dumps([asdict(c) for c in new.commits]))
    assert [r["content"]["state"] for _, c in frames for r in c["rows"]
            if r["kind"] == "OUTCOME"] == ["SEALED_UNACCEPTED"]
    assert [tuple(r["position"] for r in c.rows) for c in new.commits] == [(), (2, 3), (1,)]
    assert [r["position"] for r in old.records] == branch["initial_committed"]
    assert old.snapshot().watermark == branch["initial_watermark"] == 0
    assert new.outcome == old.outcome and new.outcome.position == branch["sealed_at"]
    assert old.acceptances == new.acceptances == 0 and new.callbacks == ()
    assert new.records == late.rows + old.records
    full = new.snapshot()
    assert full.watermark == branch["new_watermark"] == branch["barrier"] == 3
    streams = project(new.records, 10)
    assert len(full.pages) == 7 and list(streams) == branch["complete_streams"]
    assert {page["stream"]: page["rows"] for page in full.pages} == streams
    assert streams["orders"] == streams["fills"] == streams["corrections"] == []
    assert streams["positions"] == [["SYNTH", 0]] and streams["balances"] == [["USD", "1000.00"]]
    assert _read(root, original, latest, as_of=before) == old
    with pytest.raises(FileExistsError):
        GapGateway(**original, source_dir=root)


def test_s14_authority_and_original_attempt(tmp_path, original):
    root = tmp_path / "bound"
    gw, t, pending = _pending(root, original)
    other = replace(t, attempt_id="another")
    origin = replace(original["origin"], attempt=other, attempt_digest=digest(asdict(other)))
    with pytest.raises(ValueError, match="SOURCE_GAP"):
        _read(root, dict(original, origin=origin))
    with pytest.raises(ValueError, match="SOURCE_REFERENCE"):
        read_gap(root, original["config"], original["origin"], original["resolve"], "oms", "J", retained=())
    with pytest.raises(PermissionError):
        gw.seal(t.owner, t, revision=4, pending=pending.checkpoint)
    with pytest.raises(ValueError, match="INTENT_CONFLICT"):
        gw.seal("recover", other, revision=4, pending=pending.checkpoint)
    assert _read(root, original, pending.checkpoint) == pending
    gw.seal("recover", t, revision=4, pending=pending.checkpoint)
    old = _read(root, original, pending.checkpoint)
    with pytest.raises(PermissionError):
        gw.commit_marker("recover", t, sealed=old.checkpoint)
    with pytest.raises(ValueError, match="GAP_CHECKPOINT"):
        gw.commit_marker("venue", t, sealed=pending.checkpoint)
    with pytest.raises(ValueError, match="SOURCE_STOPPED"):
        gw.commit_marker("venue", t, sealed=old.checkpoint)
    assert _read(root, original, old.checkpoint) == old


def test_s14_old_cut_requires_current_prefix(tmp_path, original):
    root = tmp_path / "prefix"
    gw, t, _, old = _seal(root, original)
    earlier = copytree(root, tmp_path / "earlier")
    gw.commit_marker("venue", t, sealed=old.checkpoint)
    tip = _read(root, original, old.checkpoint).checkpoint
    with pytest.raises(ValueError, match="SOURCE_REGRESSED"):
        _read(earlier, original, tip, as_of=old.checkpoint)
    with pytest.raises(ValueError, match="GAP_CHECKPOINT"):
        _read(root, original, tip, as_of=replace(old.checkpoint, tip=tip.tip))
    with pytest.raises(ValueError, match="SOURCE_NO_CHECKPOINT"):
        _read(root, original, None, as_of=old.checkpoint)
    with pytest.raises(ValueError, match="GAP_NOT_SEALED"):
        gw.commit_marker("venue", t, sealed=old.checkpoint)
    assert _read(root, original, tip, as_of=old.checkpoint) == old


@pytest.mark.parametrize("damage,code", [("pending", "GAP_BINDING"), ("accept", "GAP_SEAL")],
                         ids=["pending", "accept"])
def test_s14_conflicting_history(tmp_path, original, damage, code):
    root = tmp_path / "conflict"
    gw, t, pending, old = _seal(root, original)
    # Even a locally self-consistent head must validate the actual persisted facts.
    with closing(sqlite3.connect(root / "source.db")) as db, db:
        db.execute("ATTACH DATABASE ? AS guard", (str(root / "checkpoint.db"),))
        data = json.loads(db.execute("SELECT body FROM frames WHERE rev=2").fetchone()[0])
        if damage == "pending":
            data["pending_id"] = data["commit_id"]
        else:
            data["rows"][0]["content"]["state"] = "ACCEPTED"
        raw = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        db.execute("UPDATE frames SET body=? WHERE rev=2", (raw,))
        db.execute("UPDATE guard.head SET tip=?", (digest([pending.checkpoint.tip, 2, raw.hex()]),))
    with pytest.raises(ValueError, match=code):
        _read(root, original, pending.checkpoint)
    with pytest.raises(ValueError, match="SOURCE_PREFIX_CHANGED"):
        _read(root, original, old.checkpoint)
    with pytest.raises(ValueError, match="SOURCE_CHANGED"):
        gw.commit_marker("venue", t, sealed=old.checkpoint)


def test_s14_contiguous_transport_gap_only(tmp_path, original):
    root = tmp_path / "continuous"
    gw = Gateway(**original, fault="BEFORE_ACCEPT", source_dir=root)
    origin = original["origin"]
    t = origin.attempt
    args = (root, original["config"], origin, original["resolve"], "oms", t.ref)
    with pytest.raises(TimeoutError, match="UNKNOWN"):
        gw.submit(t.owner, t)
    with pytest.raises(ValueError, match="SOURCE_UNDECIDED"):
        read_committed(*args, retained=())
    gw.seal("recover", t)
    before = read_committed(*args, retained=())
    assert [r["position"] for r in before.records] == [1, 2]
    assert gw.query("oms", t.ref, 4, omit_position=1).watermark == 0
    after = read_committed(*args, retained=(before.checkpoint,))
    assert after.records[:2] == before.records
    with pytest.raises(ValueError, match="GAP_FRAME"):
        _read(root, original)
