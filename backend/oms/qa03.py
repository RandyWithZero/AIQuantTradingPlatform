"""Atomic OMS spend for the isolated QA-03 single-order simulator only."""

from dataclasses import asdict, astuple, replace

from backend.core.contracts import SCOPE, cents, digest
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


def _settle_parts(tx, t4, pending):
    """Only stage this head's spend, in the same outer transaction as its batch."""
    n = pending.received
    cancel = t4.parts == "S24"
    second_fill = 2 if cancel else 3
    _require(t4.ledger_only is False and t4.recovery is None and t4.parts in ("S11", "S12", "S24")
             and n == pending.applied + 1 and 1 <= n <= (4 if cancel else 5))
    # Core locks and verifies the entire joint prefix before its first write.
    # It returns the staged decision while the OMS snapshot is still at n-1.
    view = t4.settle(tx.db, pending)
    locked = store.committed(tx.db)
    _require(locked.revision == tx.revision == t4.oms_anchor[0] + n - 1
             and digest([locked.state, locked.facts]) == digest([tx.state, tx.facts])
             and view.cursor == replace(pending, applied=n) and len(view.receipts) == n)
    ticket, receipt = t4.origin.attempt, view.receipts[-1]
    _require(tx.get("consumed_by") == receipt["attempt_id"] == ticket.attempt_id
             and tx.get("reserve")["reservation_id"] == receipt["reservation_id"] == ticket.reservation_id
             and receipt["transaction_id"] == pending.operation_id
             and tx.state["reserved"] == cents(receipt["before"]["reserved_usd"])
             and "release" not in tx.facts)
    if n in (1, second_fill):
        p1, p2 = ("qa-p1", 4), ("qa-p2", 6)
        first, second = (p2, p1) if t4.parts == "S12" else (p1, p2)
        key, shares = first if n == 1 else second
        cost = shares * 1000
        expected = dict(execution_id=key, n=n, ref=ticket.ref, attempt_id=ticket.attempt_id,
                        reservation_id=ticket.reservation_id, transaction_id=pending.operation_id,
                        shares=shares, debit_cents=cost, credit_cents=cost, consumed_cents=cost)
        _require(receipt["result"] == "BOOKED" and receipt["execution_id"] == key
                 and view.posting is not None and digest(asdict(view.posting)) == digest(expected)
                 and tx.state["status"] == ("OPEN" if n == 1 else "PARTIAL"))
        tx.add("qa03_spend", asdict(view.posting), key)
        tx.state["reserved"] -= cost
        tx.state["status"] = "PARTIAL" if n == 1 else "FILLED"
    else:
        _require(receipt["result"] == ("DUPLICATE" if t4.parts == "S11" else "STATUS")
                 and view.posting is None and receipt["batch"] is None
                 and digest(receipt["before"]) == digest(receipt["after"]))
    _require(len(view.postings) == (1 if n < second_fill else 2)
             and digest(tx.facts["qa03_spend"]) == digest({p.execution_id: asdict(p) for p in view.postings})
             and tx.state["reserved"] == cents(view.account["reserved_usd"])
             and tx.state["status"] == view.account["status"])
    tx.outcome(receipt["result"])
    return view


def settle(db, t4, pending):
    """One committed queue head. Exceptions escape the outer transaction. No retries."""
    _require(type(t4) is T4 and type(pending) is Cursor)
    with store.locked(db, "T4") as tx:
        if tx is not None:
            if getattr(t4, "parts", None) is not None:
                return _settle_parts(tx, t4, pending)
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
    if getattr(t4, "parts", None) is not None:
        # Core's parts.verify_prefix includes the physical OMS audit and
        # spend owners in this same repeatable-read snapshot.
        _require(type(t4) is T4 and t4.ledger_only is False)
        return t4.observe(db, expected, final_checkpoint=final_checkpoint)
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
