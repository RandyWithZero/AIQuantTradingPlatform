"""Read the S24 source only. The caller retains each cut before any further action."""

from dataclasses import asdict

from backend.simulator.gateway import Callback
from backend.simulator.proof import QUERY, project, record

from .contracts import decode, digest
from .ledger import HistoryError


def _check(ok, reason):
    if not ok:
        raise HistoryError(reason)


# (record count, callback count) after each original append.
_SHAPE = {1: (7, 1), 2: (8, 3), 3: (8, 4), 4: (10, 6), 5: (11, 6)}
_POSITIONS = (7, 8, 8, 8, 9, 10)
_STATUS = {1: "ACK", 3: "PARTIAL", 4: "CANCEL_PENDING", 6: "FILLED"}
_FILL = {2: ("qa-p1", "4"), 5: ("qa-p2", "6")}


def source(t4, final_checkpoint):
    from backend.simulator.source import Checkpoint, read_committed

    first = t4.s24_callbacks
    _check(type(first) is tuple and len(first) == 3
           and all(type(c) is Callback and type(c.position) is int and type(c.raw) is bytes
                   and type(c.callback_id) is str for c in first)
           and type(t4.s24_extensions) is tuple and len(t4.s24_extensions) <= 2
           and t4.recovery is None and t4.execution_id == "qa-p1" and t4.opening_usd == "1000.00"
           and decode(t4.origin.intent, "OrderIntent")["payload"]["qty"] == "10", "T4_PART_PLAN")
    checkpoints = (t4.checkpoint, *t4.s24_extensions)
    if final_checkpoint is not None:
        _check(len(checkpoints) == 3, "T4_FINAL_BARRIER")
        checkpoints += (final_checkpoint,)
    for rev, pin in enumerate(checkpoints, 2):
        _check(type(pin) is Checkpoint and type(pin.revision) is int and pin.revision == rev
               and type(pin.tip) is str and len(pin.tip) == 64, "T4_S24_CHECKPOINT")
    ticket = t4.origin.attempt
    cut = read_committed(t4.root, t4.config, t4.origin, t4.resolve, "oms", ticket.ref,
                         retained=(t4.checkpoint,))
    revision = checkpoints[-1].revision
    rows, callbacks = cut.records, cut.callbacks
    _check(cut.checkpoint == checkpoints[-1] and (len(rows), len(callbacks)) == _SHAPE[revision],
           "T4_S24_TIP")
    _check(callbacks[:3] == first and cut.outcome.state == "ACCEPTED"
           and cut.outcome.response == first[0] and cut.outcome.position == 7
           and [r["kind"] for r in rows] == (["MARKER"] * 6 + [
               "OUTCOME", "MATCH", "MATCH", "STATUS", "BARRIER"])[:len(rows)], "T4_S24_PREFIX")
    _verify_extensions(t4.origin, cut, checkpoints)
    decision = decode(t4.origin.decision, "RiskDecision")
    identifiers = []
    for seq, cb in enumerate(callbacks, 1):
        event = decode(cb.raw, "ExecutionReport")
        p = event["payload"]
        _check(cb.position == _POSITIONS[seq - 1] and p["source_sequence"] == str(seq)
               and event["trace_id"] == decision["trace_id"]
               and event["correlation_id"] == decision["correlation_id"], "T4_PART_CALLBACK")
        identifiers.append((cb.callback_id, event["event_id"], p["report_id"]))
        if seq in _STATUS:
            _check(p["event_kind"] == "STATUS" and p["status"] == _STATUS[seq]
                   and "execution_id" not in p, "T4_PART_STATUS")
        else:
            item = rows[cb.position - 1]
            body = item["content"]
            # read_committed has checked the entire economics object against this callback.
            _check(p["event_kind"] == "FILL" and (p["execution_id"], p["qty_delta"]) == _FILL[seq]
                   and (p["price"], p["fee"], p["instrument_id"], p["side"], p["security_type"])
                   == ("10.00", "0.00", "SYNTH", "BUY", "STOCK")
                   and body["order"] == cut.outcome.order_id and body["position"] == cb.position
                   and body["match"] == item["identity"] == f"match-{cb.position}", "T4_MATCH")
    _check(all(len(set(col)) == len(callbacks) for col in zip(*identifiers, strict=True)),
           "T4_PART_CALLBACK")
    terminal = revision >= 4
    qty = 10 if terminal else 4
    streams = project(rows, 10)
    _check(streams["orders"] == [dict(ref=ticket.ref, order=cut.outcome.order_id, cumulative=qty,
                                      leaves=10 - qty, status="FILLED" if terminal else "OPEN",
                                      status_at=10 if terminal else None)]
           and streams["positions"] == [["SYNTH", qty]]
           and streams["balances"] == [["USD", "900.00" if terminal else "960.00"]]
           and (not terminal or rows[9]["identity"] == cut.outcome.order_id), "T4_TERMINAL")
    if final_checkpoint is not None:
        barrier = record(11, "BARRIER", "barrier-11", dict(
            revision=t4.oms_anchor[0] + (0 if t4.ledger_only else 4), binding=asdict(ticket), query=QUERY))
        _check(digest(rows[-1]) == digest(barrier), "T4_FINAL_BARRIER")
    order = (2, 5, 4, 3) if terminal else (2,)
    return cut.outcome, tuple(callbacks[i - 1] for i in order)


def _verify_extensions(origin, cut, checkpoints):
    """Recompute all intermediate tips in this one read, including the callback-only cancel."""
    from backend.simulator.gateway import _Journal
    from backend.simulator.source import _frame, _key

    def prefix(rev):
        rows, events = _SHAPE[rev]
        return _Journal(cut.records[:rows], cut.callbacks[:events], cut.outcome, cancelling=rev == 3)

    # Use the original writer's frame format. Only revision 3 may be cancelling.
    tip = digest([digest(_key(origin)), 1, _frame(_Journal(), prefix(1)).hex()])
    for pin in checkpoints:
        rev = pin.revision
        raw = _frame(prefix(rev - 1), prefix(rev))
        tip = digest([tip, rev, raw.hex()])
        _check(tip == pin.tip, "T4_S24_PREFIX")


def verify_pins(db, t4, cursor, *, create, readonly, extending, final):
    """A stale caller cannot drop a previously recorded extension and resume at P1."""
    pins = (t4.checkpoint, *t4.s24_extensions)
    if create:
        _check(len(pins) == 1, "T4_S24_INITIAL")
        db.execute("CREATE TABLE t4_s24_cut (rev integer PRIMARY KEY, tip text NOT NULL)")
        db.execute("INSERT INTO t4_s24_cut VALUES (2,%s)", (t4.checkpoint.tip,))
    if not readonly:
        db.execute("LOCK TABLE t4_s24_cut IN SHARE ROW EXCLUSIVE MODE")
    expected = pins[:-1] if extending else pins
    _check(db.execute("SELECT rev,tip FROM t4_s24_cut ORDER BY rev").fetchall()
           == [(p.revision, p.tip) for p in expected], "T4_S24_HISTORY")
    if extending:
        _check(cursor.received == cursor.applied == 1, "T4_S24_P1_REQUIRED")
    if final:
        _check(readonly and cursor.received == cursor.applied == 4, "T4_FINAL_BARRIER")
