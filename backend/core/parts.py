"""Fixed QA-03 two-match proofs. No OMS writes or source advancement."""

import json
from dataclasses import asdict

from backend.simulator.proof import QUERY, project, record

from .contracts import SOURCE, cents, decode, digest
from .ledger import HistoryError


# One-based source sequences in delivery order. P1 and PARTIAL share position 8.
_ORDER = {"S11": (2, 2, 4, 4, 2), "S12": (4, 1, 2, 5, 3)}
_FILLS = {2: ("qa-p1", "4"), 4: ("qa-p2", "6")}
_STATUS = {1: "ACK", 3: "PARTIAL", 5: "FILLED"}


def _require(ok, reason):
    if not ok:
        raise HistoryError(reason)


def verdict(case, n):
    if case == "S24":
        _require(type(n) is int and 1 <= n <= 4, "T4_PART_SEQUENCE")
        return "BOOKED" if n <= 2 else "STATUS"
    _require(case in _ORDER and type(n) is int and 1 <= n <= 5, "T4_PART_SEQUENCE")
    if _ORDER[case][n - 1] in _STATUS:
        return "STATUS"
    return "BOOKED" if n in (1, 3) else "DUPLICATE"


def source(t4, final_checkpoint):
    """Use the retained two-match cut even when a later read barrier exists."""
    if t4.parts == "S24":
        from . import s24
        return s24.source(t4, final_checkpoint)
    from backend.simulator.source import Checkpoint, read_committed

    case, ticket = t4.parts, t4.origin.attempt
    _require(type(case) is str and case in _ORDER and t4.recovery is None
             and t4.execution_id == _FILLS[_ORDER[case][0]][0]
             and t4.opening_usd == "1000.00" and t4.checkpoint.revision == 3
             and json.loads(t4.origin.intent)["payload"]["qty"] == "10", "T4_PART_PLAN")
    cut = read_committed(t4.root, t4.config, t4.origin, t4.resolve, "oms", ticket.ref,
                         retained=(t4.checkpoint,))
    records = cut.records
    _require(len(cut.callbacks) == 5 and cut.outcome.state == "ACCEPTED"
             and cut.outcome.position == 7 and cut.callbacks[0] == cut.outcome.response
             and [r["kind"] for r in records[:10]] == ["MARKER"] * 6 + [
                 "OUTCOME", "MATCH", "MATCH", "STATUS"], "T4_SOURCE")
    if final_checkpoint is None:
        _require(cut.checkpoint == t4.checkpoint and len(records) == 10, "T4_SOURCE")
    else:
        revision = t4.oms_anchor[0] + (0 if t4.ledger_only else 5)
        barrier = record(11, "BARRIER", "barrier-11",
                         dict(revision=revision, binding=asdict(ticket), query=QUERY))
        _require(type(final_checkpoint) is Checkpoint and cut.checkpoint == final_checkpoint
                 and cut.checkpoint.revision == 4 and len(records) == 11
                 and digest(records[-1]) == digest(barrier), "T4_FINAL_BARRIER")
    streams = project(records, 10)
    order, = streams["orders"]
    _require(order["order"] == cut.outcome.order_id == records[9]["identity"]
             and order["ref"] == ticket.ref and order["status_at"] == 10
             and order["status"] == "FILLED" and order["leaves"] == 0
             and streams["positions"] == [["SYNTH", 10]]
             and streams["balances"] == [["USD", "900.00"]], "T4_TERMINAL")

    decision = json.loads(t4.origin.decision)
    identities = []
    for seq, cb in enumerate(cut.callbacks, 1):
        event = decode(cb.raw, "ExecutionReport")
        p = event["payload"]
        _require(cb.position == (7, 8, 8, 9, 10)[seq - 1] and p["source"] == SOURCE
                 and event["trace_id"] == decision["trace_id"]
                 and event["correlation_id"] == decision["correlation_id"]
                 and p["source_sequence"] == str(seq), "T4_PART_CALLBACK")
        identities.append((cb.callback_id, event["event_id"], p["report_id"]))
        if seq in _STATUS:
            _require(p["event_kind"] == "STATUS" and p["status"] == _STATUS[seq]
                     and "execution_id" not in p, "T4_PART_STATUS")
        else:
            match = records[cb.position - 1]
            body = match["content"]
            _require(p["event_kind"] == "FILL" and (p["execution_id"], p["qty_delta"]) == _FILLS[seq]
                     and (p["price"], p["fee"]) == ("10.00", "0.00")
                     and body["position"] == cb.position and body["order"] == order["order"]
                     and match["identity"] == body["match"] == f"match-{cb.position}"
                     and body["economics"] == {k: v for k, v in p.items()
                                              if k not in ("report_id", "source_sequence")},
                     "T4_MATCH")
    _require(all(len(set(column)) == 5 for column in zip(*identities, strict=True)),
             "T4_PART_CALLBACK")
    return cut.outcome, tuple(cut.callbacks[i - 1] for i in _ORDER[case])


def verify_prefix(t4, tx, initial, rows, postings, cursor, *, staged, receiving):
    """Rebuild each committed joint prefix; the current staged OMS write comes next."""
    db = tx.db
    base = t4.oms_anchor[0]
    applied = len(rows) - int(staged)
    _require(base == 5 and initial["frozen"] is False and initial["reserved"] == 10000
             and db.execute("SELECT action FROM oms_audit WHERE seq=5").fetchall() == [("READ_MAPPING",)]
             and tx.revision == base + (0 if t4.ledger_only else applied),
             "T4_PART_REVISION")
    slots = db.execute("""
        SELECT r.n,r.xmin::text,s.operation_id,s.claimed_xid::text,s.xmin::text,b.xmin::text
        FROM t4_receipt r FULL JOIN t4_ack_slot s USING(n)
        LEFT JOIN t4_batch b ON b.n=r.n ORDER BY r.n
    """).fetchall()
    _require(len(slots) == len(rows), "T4_PART_SLOT")
    txids = [str(x & 0xffffffff) for x in cursor.intake_xids]
    for n, (slot, row) in enumerate(zip(slots, rows, strict=True), 1):
        ordinal, xid, op, claim, owner, batch = slot
        code = verdict(t4.parts, n)
        _require(ordinal == n and op == row["transaction_id"] and row["result"] == code
                 and row["after"]["hold"] is None, "T4_PART_SLOT")
        _require(batch == (xid if code == "BOOKED" else None), "T4_BATCH_TRANSACTION")
        txids.append(xid)
        if claim is None:
            _require(owner == xid and (t4.ledger_only or (not receiving and n == cursor.received)),
                     "T4_PART_SLOT")
        else:
            _require(not t4.ledger_only and 0 < int(claim) < 2**64
                     and owner == str(int(claim) & 0xffffffff),
                     "T4_PART_SLOT")
            txids.append(owner)
    _require(len(set(txids)) == len(txids), "T4_PART_TRANSACTION")

    # A separate Core-only experiment never grants an ACK or consumes OMS funds.
    state = dict(initial)
    facts = {k: v for k, v in tx.facts.items() if k != "qa03_spend"}
    spends = {p.n: p for p in postings}
    audits = db.execute("""
        SELECT seq,action,result,snapshot,xmin::text FROM oms_audit WHERE seq>%s ORDER BY seq
    """, (base,)).fetchall()
    _require(len(audits) == tx.revision - base, "T4_PART_AUDIT")
    owners = {}
    for n, (seq, action, code, snap, xid) in enumerate(audits, 1):
        row = rows[n - 1]
        _require(seq == base + n and action == "T4" and code == row["result"]
                 and xid == slots[n - 1][1], "T4_PART_AUDIT")
        additions = []
        if n in spends:
            p = spends[n]
            owners[p.execution_id] = xid
            facts.setdefault("qa03_spend", {})[p.execution_id] = asdict(p)
            additions.append(["qa03_spend", p.execution_id])
            state["reserved"] -= p.consumed_cents
            state["status"] = row["after"]["status"]
        expected = dict(state=state, additions=additions, contents=digest([state, facts]))
        _require(state["reserved"] == cents(row["after"]["reserved_usd"])
                 and state["status"] == row["after"]["status"]
                 and digest(snap) == digest(expected), "T4_PART_AUDIT")
    _require(digest([tx.state, tx.facts]) == digest([state, facts]), "T4_SPEND_LINK")
    actual = db.execute("SELECT identity,xmin::text FROM oms_fact WHERE kind='qa03_spend'").fetchall()
    _require(dict(actual) == owners, "T4_SPEND_TRANSACTION")
    _require(db.execute("SELECT xmin::text FROM oms_control").fetchall()
             == db.execute("SELECT xmin::text FROM oms_audit WHERE seq=%s", (tx.revision,)).fetchall(),
             "T4_PART_TRANSACTION")
