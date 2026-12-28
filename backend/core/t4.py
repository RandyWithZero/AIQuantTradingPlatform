"""One mapped order, one disposable PostgreSQL schema per SIMULATOR/A run.

The caller owns the outer T4 transaction. Only the original Ledger decides
whether a delivery books a batch. No OMS writes, ACK, retries or release here.
"""

import json
from dataclasses import asdict, astuple, dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import Callable

from psycopg.types.json import Jsonb

from backend.data.outbox import require_transaction
from backend.oms import store
from backend.risk.dispatch import existing_access
from backend.risk.model import Session
from backend.simulator.evidence import Config, Origin, timestamp
from backend.simulator.gateway import Callback
from backend.simulator.proof import project

from . import parts as partial
from .contracts import Acceptance, SCOPE, SOURCE, cents, decode, digest
from .ledger import HistoryError, Ledger
from .recovery import Recovery


_DDL = """
CREATE TABLE t4_control (
    singleton boolean PRIMARY KEY CHECK(singleton),
    binding text NOT NULL, received bigint NOT NULL, applied bigint NOT NULL,
    CHECK (applied BETWEEN 0 AND received AND received-applied <= 1)
);
CREATE TABLE t4_inbox (
    n bigint PRIMARY KEY, callback text NOT NULL, source_position bigint NOT NULL,
    raw bytea NOT NULL, intake_xid xid8 NOT NULL DEFAULT pg_current_xact_id()
);
CREATE TABLE t4_receipt (
    n bigint PRIMARY KEY REFERENCES t4_inbox, audit jsonb NOT NULL
);
CREATE TABLE t4_ack_slot (
    n bigint PRIMARY KEY REFERENCES t4_receipt,
    operation_id text UNIQUE NOT NULL, claimed_xid xid8 UNIQUE
);
CREATE TABLE t4_batch (
    execution_id text PRIMARY KEY, n bigint UNIQUE NOT NULL REFERENCES t4_receipt,
    ref text NOT NULL, attempt_id text NOT NULL, reservation_id text NOT NULL,
    transaction_id text UNIQUE NOT NULL, shares bigint NOT NULL CHECK(shares>0),
    debit_cents bigint NOT NULL CHECK(debit_cents>0),
    credit_cents bigint NOT NULL CHECK(credit_cents=debit_cents),
    consumed_cents bigint NOT NULL CHECK(consumed_cents>=debit_cents)
);
"""


def _check(ok, reason):
    if not ok:
        raise HistoryError(reason)


def _one(cursor):
    _check(cursor.rowcount == 1, "T4_WRITE_MISMATCH")


@dataclass(frozen=True)
class Cursor:
    binding: str
    received: int
    applied: int
    # Full top-level IDs retained by the caller, never reconstructed from inbox rows.
    intake_xids: tuple[int, ...] = ()
    # Retain the delivery fingerprint before settlement, even if the writer exits.
    operation_id: str | None = None


@dataclass(frozen=True)
class Posting:
    execution_id: str
    n: int
    ref: str
    attempt_id: str
    reservation_id: str
    transaction_id: str
    shares: int
    debit_cents: int
    credit_cents: int
    consumed_cents: int


@dataclass(frozen=True)
class View:
    cursor: Cursor
    account: dict
    receipts: tuple[dict, ...]
    posting: Posting | None
    postings: tuple[Posting, ...] = ()


def _lock(db, *, create=False):
    # Serialize even with callers using store.locked. Do not rely on an
    # earlier read of OMS, or permit concurrent direct edits of its evidence.
    require_transaction(db)
    _check(db.execute("SHOW transaction_isolation").fetchone() == ("read committed",),
           "T4_ISOLATION")
    _check(db.execute("SELECT environment,account_id FROM oms_control FOR UPDATE").fetchall()
           == [SCOPE], "T4_ACCOUNT")
    db.execute("""LOCK TABLE oms_fact, oms_audit, data01.intake, data01.delivery IN SHARE MODE""")
    if not create:
        db.execute("""LOCK TABLE t4_control, t4_inbox, t4_receipt, t4_batch
                      IN SHARE ROW EXCLUSIVE MODE""")


def _account(db, readonly):
    if not readonly:
        return store.committed(db)
    # FOR SHARE is not available in the independent READ ONLY transaction.
    row, = db.execute("""SELECT state,revision,fingerprint,damaged FROM oms_control
                         WHERE environment=%s AND account_id=%s""", SCOPE).fetchall()
    state, revision, anchor, damaged = row
    facts = store._read(db)
    _check(damaged is False and store._intact(db, revision, anchor, state, facts),
           "HISTORY_DAMAGED")
    return store.Locked(db, state, facts, revision)


def _original_transactions(db, recovery):
    """The original CALL maps directly, or rolls back before RECOVER and T3."""
    actions = ["T1", "RECEIVE", "T2"]
    actions.extend(["CALL"] if recovery is None else ["RECOVER", "T3"])
    audits = db.execute("""SELECT seq,action,xmin::text FROM oms_audit
                           WHERE seq <= %s ORDER BY seq""", (len(actions),)).fetchall()
    _check([(seq, action) for seq, action, _ in audits] == list(enumerate(actions, 1)),
           "T4_ORIGINAL_TRANSACTION")
    xids = tuple(xid for _, _, xid in audits)
    _check(len(set(xids)) == len(actions), "T4_ORIGINAL_TRANSACTION")
    t1, receive, t2 = xids[:3]
    facts = dict(db.execute("SELECT kind,xmin::text FROM oms_fact WHERE identity='one'").fetchall())
    _check(db.execute("SELECT xmin::text FROM data01.intake").fetchall() == [(t1,)]
           and all(facts.get(k) == t1 for k in ("originals", "binding", "reserve")),
           "T4_RESERVATION_TRANSACTION")
    _check(db.execute("SELECT xmin::text FROM data01.delivery").fetchall() == [(receive,)]
           and facts.get("work") == receive, "T4_HANDOFF_TRANSACTION")
    _check(all(facts.get(k) == t2 for k in ("attempt", "attempt_hash", "consumed_by")),
           "T4_ATTEMPT_TRANSACTION")
    _check(facts.get("mapping") == xids[-1], "T4_MAPPING_TRANSACTION")
    return xids


def _acceptance(tx, origin, binding, outcome, posting, recovery, *, parts=False):
    db = tx.db
    t = origin.attempt
    raw, decision = origin.intent, origin.decision
    risk = json.loads(decision)["payload"]
    original = tx.get("originals")
    attempt = tx.get("attempt")
    kinds = {"originals", "reserve", "binding", "work", "attempt", "attempt_hash", "consumed_by", "mapping"}
    _check(set(tx.facts) - {"qa03_spend"} == kinds
           and all(set(tx.facts[k]) == {"one"} for k in kinds)
           and type(original) is dict and type(attempt) is dict
           and tx.state["frozen"] is (recovery is not None)
           and tx.state["since"] is None, "T4_HOLD")
    issuance = json.loads(original["issuance"])
    work = [t.ref, t.ref, t.grant.authorization_id, t.reservation_id]
    _check(original["intent"].encode() == raw and original["decision"].encode() == decision
           and original["signal"].encode() == origin.signal and tx.get("work") == work
           and (issuance["environment"], issuance["account_id"]) == SCOPE
           and issuance["decision_hash"] == t.grant.decision_hash
           and issuance["authorization_id"] == work[2] and issuance["reservation_id"] == work[3]
           and issuance["decision_event_id"] == t.grant.decision_event
           and issuance["valid_from"] == timestamp(t.grant.valid_from)
           and issuance["expires_at"] == timestamp(t.grant.expires)
           and issuance["risk_version"] == t.grant.risk_version,
           "T4_ORIGINALS")
    rows = db.execute("""SELECT intent_id::text,authorization_id::text,intent,decision,issuance,issuance_hash
                          FROM data01.inbox
                          WHERE environment=%s AND account_id=%s""", SCOPE).fetchall()
    _check(digest(rows) == digest([[t.ref, work[2], json.loads(raw), json.loads(decision),
                                    issuance, digest(issuance)]]),
           "T4_HANDOFF")
    _check(attempt["attempt_id"] == tx.get("consumed_by") == t.attempt_id
           and attempt["binding_hash"] == tx.get("binding") == binding
           and digest(tx.state["lease"]) == digest(attempt["lease"])
           and digest(attempt) == tx.get("attempt_hash")
           and digest(attempt["lease"]) == digest(dict(holder=t.owner, epoch=t.epoch,
                                                       expires_at=timestamp(t.lease_end))),
           "T4_ATTEMPT")
    ack = outcome.response
    expected = dict(ref=t.ref, order=outcome.order_id, position=outcome.position,
                    ack=ack.raw.decode(), callback=ack.callback_id)
    _check(digest(tx.get("mapping")) == digest(expected), "T4_MAPPING")
    qty = int(risk["max_qty"])
    limit = cents(json.loads(raw)["payload"]["limit_price"])
    total = cents(risk["reserved_amount"])
    reserve = dict(scope=SCOPE, intent_id=t.ref, reservation_id=t.reservation_id, instrument="SYNTH",
                   currency="USD", state="READY", shares=qty, limit_cents=limit, reserved_cents=total)
    _check(total == 10000 and digest(tx.get("reserve")) == digest(reserve)
           and type(tx.state["reserved"]) is int,
           "T4_RESERVATION")
    # Until Relay joins this transaction, OMS must retain the full original
    # amount. A zero alone is never proof of consumption.
    if parts:
        # Reconstruct every partial spend from the receipt prefix below.
        _check(tx.state["status"] in ("OPEN", "PARTIAL", "FILLED"), "T4_RESERVATION")
    elif tx.state["status"] == "OPEN":
        _check(tx.state["reserved"] == total and "qa03_spend" not in tx.facts, "T4_RESERVATION")
    else:
        _check(posting is not None and tx.state["status"] == "FILLED" and tx.state["reserved"] == 0
               and digest(tx.facts.get("qa03_spend")) == digest({posting.execution_id: asdict(posting)}),
               "T4_SPEND_LINK")
        _check(db.execute("""SELECT s.xmin=b.xmin AND b.xmin=r.xmin
                             FROM oms_fact s JOIN t4_batch b ON b.execution_id=s.identity
                             JOIN t4_receipt r ON r.n=b.n WHERE s.kind='qa03_spend'"""
                          ).fetchall() == [(True,)], "T4_SPEND_TRANSACTION")
    return Acceptance(SCOPE, SOURCE, t.attempt_id, tx.get("consumed_by"), t.epoch, t.ref,
                      t.order_hash, t.grant.decision_hash, t.grant.authorization_id,
                      t.reservation_id, risk["reserved_amount"])


@dataclass(frozen=True)
class T4:
    """Trusted caller retains T2, T1 binding and the observed source cut outside this DB."""

    origin: Origin
    binding_hash: str
    session: Session
    root: Path
    config: Config
    resolve: Callable
    checkpoint: object
    opening_usd: str
    execution_id: str
    oms_anchor: tuple[int, str]
    recovery: Recovery | None = None
    parts: str | None = None
    ledger_only: bool = False
    s24_callbacks: tuple[Callback, ...] | None = None
    s24_extensions: tuple = ()

    def part_callbacks(self, final_checkpoint=None):
        """Original callbacks in delivery order, limited to the admitted prefix."""
        _check(existing_access(self.session, "REPORT", SCOPE)
               and self.session.principal == "sim1", "T4_FORBIDDEN")
        return partial.source(self, final_checkpoint)[1]

    def _source(self, final_checkpoint, *, revision=None):
        # The persistent source is supplied by the QA-03 combination (#50).
        # There is deliberately no in-memory fallback.
        from backend.simulator.source import read_committed

        t = self.origin.attempt
        cut = read_committed(self.root, self.config, self.origin, self.resolve, "oms", t.ref,
                             retained=(self.checkpoint,))
        _check(cut.outcome.state == "ACCEPTED"
               and len(cut.callbacks) == 3, "T4_SOURCE")
        ack, fill, done = cut.callbacks
        if self.recovery is not None:
            _check(type(self.recovery) is Recovery, "T4_RECOVERY_CASE")
            self.recovery.verify_source(self, cut, final_checkpoint, revision)
        elif final_checkpoint is None:
            _check(cut.checkpoint == self.checkpoint and len(cut.records) == done.position,
                   "T4_SOURCE")
        else:
            # Retain the fill prefix above. Only the final QA-03 read barrier
            # may extend it, and only during a read with a separately kept tip.
            _check(cut.checkpoint == final_checkpoint
                   and cut.checkpoint.revision == self.checkpoint.revision + 1
                   and len(cut.records) == done.position + 1
                   and cut.records[-1]["kind"] == "BARRIER", "T4_FINAL_BARRIER")
        event = decode(fill.raw, "ExecutionReport")
        p = event["payload"]
        matches = [r for r in cut.records if r["kind"] == "MATCH"]
        terminal = [r for r in cut.records if r["kind"] == "STATUS"]
        order, = project(cut.records, 10)["orders"]
        _check(ack == cut.outcome.response and ack.position == cut.outcome.position
               and decode(ack.raw, "ExecutionReport")["payload"]["status"] == "ACK"
               and ack.position < fill.position < done.position
               and decode(done.raw, "ExecutionReport")["payload"]["status"] == "FILLED"
               and len(terminal) == 1 and terminal[0]["position"] == done.position
               and terminal[0]["identity"] == order["order"] == cut.outcome.order_id
               and order["status_at"] == done.position and order["ref"] == t.ref
               and terminal[0]["content"]["status"] == order["status"] == "FILLED",
               "T4_TERMINAL")
        economics = {k: v for k, v in p.items() if k not in ("report_id", "source_sequence")}
        _check(len(matches) == 1 and matches[0]["position"] == fill.position
               and matches[0]["identity"] == matches[0]["content"]["match"]
               and matches[0]["content"]["position"] == fill.position
               and matches[0]["content"]["order"] == cut.outcome.order_id
               and digest(matches[0]["content"]["binding"]) == self.origin.attempt_digest
               and matches[0]["content"]["economics"] == economics
               and p["event_kind"] == "FILL" and p["execution_id"] == self.execution_id
               and p["qty_delta"] == json.loads(self.origin.intent)["payload"]["qty"] == "10"
               and (p["price"], p["fee"], self.opening_usd) == ("10.00", "0.00", "1000.00")
               and event["trace_id"] == json.loads(self.origin.decision)["trace_id"], "T4_MATCH")
        return cut.outcome, fill

    def _restore(self, db, expected, *, create=False, readonly=False, final_checkpoint=None,
                 staged=False, receiving=False, extending=False):
        _check(existing_access(self.session, "REPORT", SCOPE)
               and self.session.principal == "sim1", "T4_FORBIDDEN")
        if not readonly:
            _lock(db, create=create)
        multiple = self.parts is not None
        cancel_case = self.parts == "S24"
        _check(cancel_case or (self.s24_callbacks is None and self.s24_extensions == ()
                               and not extending), "T4_PART_PLAN")
        if cancel_case and create:
            _check(self.s24_extensions == (), "T4_S24_INITIAL")
        _check(type(self.ledger_only) is bool and (multiple or not self.ledger_only)
               and (not multiple or self.recovery is None), "T4_PART_PLAN")
        if multiple and not readonly and not create:
            db.execute("LOCK TABLE t4_ack_slot IN SHARE ROW EXCLUSIVE MODE")
        tx = _account(db, readonly)
        original_xids = _original_transactions(db, self.recovery)
        seq, tip = self.oms_anchor
        _check(type(seq) is int and 4 <= seq <= tx.revision and type(tip) is str,
               "T4_OMS_ANCHOR")
        anchors = db.execute("SELECT after_hash,snapshot FROM oms_audit WHERE seq=%s",
                             (seq,)).fetchall()
        _check(len(anchors) == 1 and anchors[0][0] == tip, "T4_OMS_ANCHOR")
        snapshot = anchors[0][1]
        originals = {k: group for k, group in tx.facts.items() if k != "qa03_spend"}
        _check(snapshot["state"]["status"] == "OPEN"
               and snapshot["contents"] == digest([snapshot["state"], originals]),
               "T4_OMS_ORIGINALS")
        if self.recovery is not None:
            _check(type(self.recovery) is Recovery, "T4_RECOVERY_CASE")
            # Inside settle the new receipt precedes Relay's matching OMS write.
            applied = 0 if create else expected.applied - int(staged)
            self.recovery.verify_history(tx, self.oms_anchor, applied)
        if multiple:
            outcome, deliveries = partial.source(self, final_checkpoint)
            fill = deliveries[0]
        else:
            outcome, fill = self._source(final_checkpoint, revision=tx.revision)
        batches = [] if create else [Posting(*r) for r in db.execute("SELECT * FROM t4_batch ORDER BY n")]
        _check(len(batches) <= (2 if multiple else 1), "T4_BATCH")
        posting = batches[0] if batches else None
        accepted = _acceptance(tx, self.origin, self.binding_hash, outcome, posting, self.recovery,
                               parts=multiple)
        book = Ledger(intent=self.origin.intent, decision=self.origin.decision, accepted=accepted,
                      cash={"USD": self.opening_usd}, live_enabled=self.config.live_enabled,
                      allow_options=self.config.allow_options)
        scope = db.execute("SELECT current_database(),current_schema()").fetchone()
        key = digest([scope, self.oms_anchor, original_xids, self.origin.generation, self.origin.attempt_digest,
                      self.binding_hash, self.execution_id, asdict(self.checkpoint),
                      asdict(accepted), self.opening_usd, fill.callback_id, fill.position,
                      sha256(fill.raw).hexdigest()])
        if self.recovery is not None:
            key = digest([key, asdict(self.recovery)])
        if multiple:
            # S24's initial binding includes the original r2 tip, not future events.
            bound = deliveries[:1] if cancel_case else deliveries
            key = digest([key, self.parts, self.ledger_only,
                          [(cb.callback_id, cb.position, sha256(cb.raw).hexdigest()) for cb in bound]])
        if create:
            db.execute(_DDL)
            _one(db.execute("INSERT INTO t4_control VALUES (true,%s,0,0)", (key,)))
            expected = Cursor(key, 0, 0)
        controls = db.execute("SELECT binding,received,applied FROM t4_control").fetchall()
        _check(type(expected) is Cursor and expected.binding == key and type(expected.received) is int
               and type(expected.applied) is int and controls == [(key, expected.received, expected.applied)],
               "T4_CURSOR")
        if cancel_case:
            from .s24 import verify_pins
            verify_pins(db, self, expected, create=create, readonly=readonly, extending=extending,
                        final=final_checkpoint is not None)
        if multiple:
            _check(0 <= expected.applied <= expected.received <= len(deliveries), "T4_PART_SEQUENCE")
            if receiving:
                _check(expected.received == expected.applied, "T4_PENDING")
                _check(expected.received < len(deliveries), "T4_PART_SEQUENCE")
            fill = deliveries[max(0, expected.received - 1)]
        xids = expected.intake_xids
        _check(type(xids) is tuple and len(xids) == expected.received
               and all(type(x) is int and 0 < x < 2**64 for x in xids)
               and len(set(xids)) == len(xids), "T4_INTAKE_TRANSACTION")
        inbox = db.execute("""SELECT n,callback,source_position,raw,xmin::text,intake_xid::text
                              FROM t4_inbox ORDER BY n""").fetchall()
        receipts = db.execute("SELECT n,audit FROM t4_receipt ORDER BY n").fetchall()
        _check(len(inbox) == expected.received and len(receipts) == expected.applied, "T4_PREFIX")
        for n, (row, xid) in enumerate(zip(inbox, xids, strict=True), 1):
            cb = deliveries[n - 1] if multiple else fill
            _check(row[:4] == (n, cb.callback_id, cb.position, cb.raw), "T4_ENVELOPE")
            # xmin is a 32-bit xid; retain and compare the full xid8 as well.
            _check(row[4:] == (str(xid & 0xffffffff), str(xid)), "T4_INTAKE_TRANSACTION")
        for n, (ordinal, audit) in enumerate(receipts, 1):
            _check(ordinal == n, "T4_SEQUENCE")
            cb = deliveries[n - 1] if multiple else fill
            book._restore_receipt(cb.raw, cb.callback_id, audit)
        rows = tuple(book.audit())
        if expected.received > expected.applied:
            op = book._next_delivery(fill.raw, fill.callback_id).fingerprint
        else:
            op = rows[-1]["transaction_id"] if rows else None
        _check(expected.operation_id == op, "T4_OPERATION")
        if multiple:
            postings = tuple(_posting(row, accepted.mapped_ref, parts=self.parts)
                             for row in rows if row["result"] == "BOOKED")
            _check(tuple(batches) == postings, "T4_BATCH")
            partial.verify_prefix(self, tx, snapshot["state"], rows, postings, expected,
                                  staged=staged, receiving=receiving or extending)
            current = postings[-1] if postings and postings[-1].n == expected.received else None
            if receiving:
                fill = deliveries[expected.received]
            return book, fill, View(expected, book.account(), rows, current, postings)
        _check(posting == (_posting(rows[0], accepted.mapped_ref) if rows else None), "T4_BATCH")
        return book, fill, View(expected, book.account(), rows, posting)

    def initialize(self, db):
        """Once after the source match, in a new schema. Never reinitialize on restart."""
        store._idle(db)
        with db.transaction():
            return self._restore(db, None, create=True)[2]

    def advance_s24(self, db, expected: Cursor, checkpoint):
        """Retain exactly one new cut after committed D1. Never request a cancel or a fill."""
        _check(self.parts == "S24" and type(self.s24_extensions) is tuple
               and len(self.s24_extensions) < 2, "T4_S24_CHECKPOINT")
        candidate = replace(self, s24_extensions=(*self.s24_extensions, checkpoint))
        store._idle(db)
        with db.transaction():
            # Rebuild the original account, posted P1, OMS spend and claimed joint
            # slot before appending the next pin. Delivery confirmation is external.
            candidate._restore(db, expected, extending=True)
            _one(db.execute("INSERT INTO t4_s24_cut VALUES (%s,%s)",
                            (checkpoint.revision, checkpoint.tip)))
            candidate._restore(db, expected)
        return candidate

    def receive(self, db, expected: Cursor, callback: Callback):
        """Independent intake commit. Do not receive again to repair a pending head."""
        store._idle(db)
        with db.transaction():
            book, fill, view = self._restore(db, expected, receiving=True)
            _check(expected.received == expected.applied, "T4_PENDING")
            _check(type(callback) is Callback and type(callback.raw) is bytes
                   and type(callback.position) is int and callback == fill, "T4_CALLBACK")
            n = view.cursor.received + 1
            xid = int(db.execute("SELECT pg_current_xact_id()::text").fetchone()[0])
            _one(db.execute("INSERT INTO t4_inbox(n,callback,source_position,raw) VALUES (%s,%s,%s,%s)",
                            (n, fill.callback_id, fill.position, fill.raw)))
            _one(db.execute("UPDATE t4_control SET received=%s", (n,)))
            mark = replace(expected, received=n, intake_xids=(*expected.intake_xids, xid),
                           operation_id=book._next_delivery(fill.raw, fill.callback_id).fingerprint)
            self._restore(db, mark)
        return mark

    def settle(self, db, expected: Cursor) -> View:
        """Caller must propagate all errors through its outermost account transaction."""
        book, fill, view = self._restore(db, expected)
        n = expected.received
        _check(n == expected.applied + 1, "T4_NO_PENDING")
        _check(db.execute("SELECT intake_xid <> pg_current_xact_id() FROM t4_inbox WHERE n=%s",
                          (n,)).fetchone() == (True,), "T4_UNCOMMITTED_INTAKE")
        code = book.consume(fill.raw, source=SOURCE, callback_id=fill.callback_id)
        required = (partial.verdict(self.parts, n) if self.parts is not None
                    else "BOOKED" if view.posting is None else "DUPLICATE")
        _check(code == required, "T4_VERDICT")
        audit = book.audit()[-1]
        _check(audit["transaction_id"] == expected.operation_id, "T4_OPERATION")
        _one(db.execute("INSERT INTO t4_receipt VALUES (%s,%s)", (n, Jsonb(audit))))
        _one(db.execute("INSERT INTO t4_ack_slot(n,operation_id) VALUES (%s,%s)",
                        (n, expected.operation_id)))
        if code == "BOOKED":
            posting = _posting(audit, self.origin.attempt.ref, parts=self.parts)
            _one(db.execute("INSERT INTO t4_batch VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                            astuple(posting)))
        _one(db.execute("UPDATE t4_control SET applied=%s", (n,)))
        return self._restore(db, replace(expected, applied=n), staged=True)[2]

    def observe(self, db, expected: Cursor, *, final_checkpoint=None) -> View:
        """Independent consistent snapshot, with no write or re-delivery."""
        store._idle(db)
        with db.transaction():
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            return self._restore(db, expected, readonly=True, final_checkpoint=final_checkpoint)[2]


def _posting(audit, ref, *, parts=None):
    batch = audit["batch"]
    n = audit["received_sequence"]
    booked = (1, 2) if parts == "S24" else (1, 3) if parts else (1,)
    _check(audit["result"] == "BOOKED" and batch and n in booked
           and audit["after"]["status"] == ("PARTIAL" if parts and n == 1 else "FILLED"), "T4_BATCH")
    return Posting(batch["execution_id"], n, ref, audit["attempt_id"],
                   audit["reservation_id"], audit["transaction_id"], batch["shares"],
                   cents(batch["securities_debit"]), cents(batch["cash_credit"]),
                   cents(audit["before"]["reserved_usd"]) - cents(audit["after"]["reserved_usd"]))
