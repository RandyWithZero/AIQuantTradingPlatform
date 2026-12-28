"""Atomic OMS spend for the isolated S01/S02 single-order simulator only."""

from dataclasses import asdict, astuple

from backend.core.contracts import SCOPE, digest
from backend.core.ledger import HistoryError
from backend.core.t4 import Cursor, T4
from backend.oms import store


def _require(ok):
    if not ok:
        raise HistoryError("OMS_SPEND_MISMATCH")


def _check_prefix(tx, t4, applied):
    """Reject a Core-only prefix. Never retrofit an earlier batch to a new spend."""
    ticket = t4.origin.attempt
    _require(tx.revision == t4.oms_anchor[0] + applied and "release" not in tx.facts)
    _require(tx.get("consumed_by") == tx.get("attempt")["attempt_id"] == ticket.attempt_id)
    _require(tx.get("reserve")["reservation_id"] == tx.get("work")[3] == ticket.reservation_id)
    _require(tx.get("mapping")["ref"] == ticket.ref and tx.get("reserve")["reserved_cents"] == 10000)
    _require(type(tx.state["reserved"]) is int)
    if not applied:
        _require(tx.state["status"] == "OPEN" and tx.state["reserved"] == 10000
                 and "qa03_spend" not in tx.facts)
    else:
        _require(tx.state["status"] == "FILLED" and tx.state["reserved"] == 0
                 and set(tx.facts.get("qa03_spend", {})) == {t4.execution_id})


def _check_audits(tx, t4, receipts):
    """Check the physical joins, including the already spent prefix on replay."""
    base, tip = t4.oms_anchor
    db = tx.db
    _require(db.execute("SELECT after_hash FROM oms_audit WHERE seq=%s", (base,)).fetchone() == (tip,))
    rows = db.execute("""
        SELECT a.seq, a.result, a.snapshot, a.xmin::text, r.xmin::text, r.audit, i.xmin::text
        FROM oms_audit a JOIN t4_receipt r ON a.seq=%s+r.n JOIN t4_inbox i ON i.n=r.n
        WHERE a.action='T4' ORDER BY a.seq
    """, (base,)).fetchall()
    _require(len(rows) == len(receipts))
    xids = set()
    for n, (seq, code, snapshot, audit_xid, receipt_xid, audit, intake_xid) in enumerate(rows, 1):
        _require(seq == base + n and code == ("BOOKED" if n == 1 else "DUPLICATE")
                 and digest(audit) == digest(receipts[n - 1]) and audit_xid == receipt_xid
                 and snapshot["additions"] == ([["qa03_spend", t4.execution_id]] if n == 1 else [])
                 and digest(snapshot["state"]) == digest(tx.state))
        xids.update((audit_xid, intake_xid))
    _require(len(xids) == 2 * len(rows))
    if rows:
        _require(db.execute("SELECT xmin::text FROM oms_control").fetchall() == [(rows[-1][3],)])
        _require(db.execute("SELECT xmin::text FROM oms_fact WHERE kind='qa03_spend'").fetchall()
                 == [(rows[0][3],)])


def _posting(t4, view):
    ticket = t4.origin.attempt
    receipt = view.receipts[0]
    expected = dict(execution_id=t4.execution_id, n=1, ref=ticket.ref,
                    attempt_id=ticket.attempt_id, reservation_id=ticket.reservation_id,
                    transaction_id=receipt["transaction_id"], shares=10, debit_cents=10000,
                    credit_cents=10000, consumed_cents=10000)
    _require(view.posting is not None and digest(asdict(view.posting)) == digest(expected))
    _require(receipt["result"] == "BOOKED" and receipt["batch"] is not None)
    return asdict(view.posting)


def settle(db, t4, pending):
    """One committed queue head. Exceptions escape the outer transaction. No retries."""
    _require(type(t4) is T4 and type(pending) is Cursor)
    with store.locked(db, "T4") as tx:
        if tx is not None:
            _check_prefix(tx, t4, pending.applied)
            # Core reacquires this account on the same connection and protects
            # history, intake and the batch tables until store.locked commits.
            view = t4.settle(tx.db, pending)
            locked = store.committed(tx.db)
            _require(locked.revision == tx.revision and
                     digest([locked.state, locked.facts]) == digest([tx.state, tx.facts]))
            _check_audits(locked, t4, view.receipts[:-1])
            posting = _posting(t4, view)
            receipt = view.receipts[-1]
            _require(receipt["execution_id"] == t4.execution_id
                     and receipt["attempt_id"] == posting["attempt_id"]
                     and receipt["reservation_id"] == posting["reservation_id"])
            if pending.applied == 0:
                _require(receipt["result"] == "BOOKED" and pending.received == 1)
                tx.add("qa03_spend", posting, t4.execution_id)
                tx.state["reserved"] -= posting["consumed_cents"]
                tx.state["status"] = "FILLED"
            else:
                _require(receipt["result"] == "DUPLICATE" and receipt["batch"] is None
                         and digest(tx.get("qa03_spend", t4.execution_id)) == digest(posting))
            tx.outcome(receipt["result"])
    if tx is None:
        # Let store.locked commit its damage/freeze marker only.
        raise ValueError("HISTORY_DAMAGED")
    return view


def observe(db, t4, expected, *, final_checkpoint=None):
    """Read only. Match Core's restored prefix to the actual OMS audit and insert xids."""
    view = t4.observe(db, expected, final_checkpoint=final_checkpoint)
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        state, revision, anchor, damaged = db.execute(
            "SELECT state,revision,fingerprint,damaged FROM oms_control "
            "WHERE environment=%s AND account_id=%s", SCOPE).fetchone()
        facts = store._read(db)
        _require(not damaged and store._intact(db, revision, anchor, state, facts))
        tx = store.Locked(db, state, facts, revision)
        _check_prefix(tx, t4, expected.applied)
        _require(db.execute("SELECT binding,received,applied FROM t4_control").fetchall() ==
                 [(expected.binding, expected.received, expected.applied)])
        _check_audits(tx, t4, view.receipts)
        batches = db.execute("SELECT * FROM t4_batch").fetchall()
        _require(batches == ([astuple(view.posting)] if view.posting else []))
        if view.receipts:
            _require(db.execute("SELECT b.xmin=s.xmin FROM t4_batch b JOIN oms_fact s "
                                "ON b.execution_id=s.identity WHERE s.kind='qa03_spend'").fetchall()
                     == [(True,)])
            _require(digest(tx.get("qa03_spend", t4.execution_id)) == digest(_posting(t4, view)))
    return view
