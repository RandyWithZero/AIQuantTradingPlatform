"""Local simulator consumption ACK inbox. No transport, settlement or retry."""

import json
import os
from collections.abc import Callable
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from hashlib import sha256

from backend.core.ack import ConsumptionAck
from backend.core.contracts import digest
from backend.core.t4 import Cursor, T4
from backend.oms.qa03 import observe

from .evidence import Config, integer, require
from .parts_receipts import check_parts, deliveries, verify_postings
from .source import Checkpoint, _transaction


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    claim_xid: int
    message: ConsumptionAck


def _root(t4):
    require(type(t4) is T4 and type(t4.config) is Config, "ACK_CONTEXT")
    t4.config.check()
    require(type(t4.checkpoint) is Checkpoint, "ACK_CONTEXT")
    if getattr(t4, "parts", None) is None:
        require(t4.execution_id == "qa-e1", "ACK_CONTEXT")
    else:
        check_parts(t4)
    return t4.root.absolute() / "consumption"


def _observe(reader, t4, cursor, final_checkpoint=None):
    if getattr(t4, "parts", None) is not None:
        # The joint parts reader checks every OMS spend, audit and T4 slot.
        return t4.observe(reader, cursor, final_checkpoint=final_checkpoint)
    return observe(reader, t4, cursor, final_checkpoint=final_checkpoint)


def enroll(connect, t4, initial):
    """Only immediately after T4.initialize, before the first intake."""
    root = _root(t4)
    if getattr(t4, "parts", None) == "S24":
        require(t4.s24_extensions == (), "ACK_INITIAL")
    require(type(initial) is Cursor and integer(initial.received) and integer(initial.applied)
            and initial == Cursor(initial.binding, 0, 0),
            "ACK_INITIAL")
    with closing(connect()) as db:
        require(db.autocommit and not _observe(db, t4, initial).receipts
                and not db.execute("SELECT n FROM t4_ack_slot").fetchall(), "ACK_INITIAL")
    if getattr(t4, "parts", None) is not None:
        deliveries(t4)
    root.mkdir(mode=0o700)
    # Reuse the gateway's atomic local two-file transaction in a separate
    # directory. No writes to the source log, OMS or T4.
    with _transaction(root, "rwc") as db:
        db.execute("""CREATE TABLE receipts(
            n INTEGER PRIMARY KEY, operation TEXT UNIQUE NOT NULL,
            receipt_id TEXT UNIQUE NOT NULL, claim TEXT UNIQUE NOT NULL, body BLOB NOT NULL)""")
        db.execute("CREATE TABLE guard.head(binding TEXT PRIMARY KEY, n INTEGER, tip TEXT)")
        db.execute("INSERT INTO guard.head VALUES (?,0,?)", (initial.binding, digest([])))


def _wire(message):
    return json.dumps(asdict(message), sort_keys=True, separators=(",", ":")).encode()


def _bound(message, expected):
    # Python compares True and 1 as equal. Check exact types as well as values.
    return (type(message) is ConsumptionAck and type(message.scope) is tuple
            and all(type(v) is str for v in message.scope)
            and all(type(v) is type(getattr(expected, k)) for k, v in vars(message).items())
            and message == expected)


def _evidence(connect, t4, pending, final_checkpoint):
    """Derive the expected prefix without using the incoming message or inbox."""
    require(type(pending) is Cursor and integer(pending.received, 1)
            and integer(pending.applied) and pending.received == pending.applied + 1
            and type(pending.operation_id) is str and pending.operation_id, "ACK_PENDING")
    current = replace(pending, applied=pending.received)
    with closing(connect()) as reader:
        require(reader.autocommit, "ACK_READER")
        view = _observe(reader, t4, current, final_checkpoint)
        # Plain SELECT: the sender holds the claimed slot FOR UPDATE until
        # deliver returns. This reader never attempts to acquire that lock.
        slots = reader.execute("""SELECT n,operation_id,claimed_xid::text,xmin::text
                                  FROM t4_ack_slot ORDER BY n""").fetchall()
    require(len(slots) == len(view.receipts) == current.received, "ACK_SLOTS")
    if getattr(t4, "parts", None) is None:
        plan = None
        _, fill = t4._source(final_checkpoint)
    else:
        plan = deliveries(t4, final_checkpoint)
        verify_postings(plan, view)
    t = t4.origin.attempt
    expected = []
    for n, (audit, slot) in enumerate(zip(view.receipts, slots, strict=True), 1):
        op = audit["transaction_id"]
        xid = slot[2]
        require(slot[:2] == (n, op) and xid is not None and 0 < int(xid) < 2**64
                and slot[3] == str(int(xid) & 0xffffffff), "ACK_CLAIM")
        if plan is None:
            callback, execution_id = fill, t4.execution_id
        else:
            delivery = plan[n - 1]
            callback = delivery.callback
            execution_id = delivery.verify_audit(audit)
        message = ConsumptionAck(t.scope, t4.origin.generation, current.binding, t.ref,
                                 t.attempt_id, t.reservation_id, execution_id, callback.callback_id,
                                 callback.position, sha256(callback.raw).hexdigest(), n,
                                 current.intake_xids[n - 1], op, audit["result"])
        expected.append((message, int(xid)))
    return expected


def _tip(receipts):
    return digest([asdict(r) for r in receipts])


def _load(db, binding, expected, retained):
    rows = db.execute("SELECT n,operation,receipt_id,claim,body FROM receipts ORDER BY n").fetchall()
    head = db.execute("SELECT binding,n,tip FROM guard.head").fetchall()
    require(len(rows) in (len(expected) - 1, len(expected)), "ACK_GAP")
    found = []
    for row, (original, claim) in zip(rows, expected[:len(rows)], strict=True):
        n, op, identity, xid, body = row
        require((n, op, xid) == (original.n, original.operation_id, str(claim))
                and type(identity) is str and len(identity) == 32
                and body == _wire(original), "ACK_RECEIPT")
        # Return the receiver's stored fields, never a projection of a sender result.
        payload = json.loads(body)
        payload["scope"] = tuple(payload["scope"])
        found.append(Receipt(identity, int(xid), ConsumptionAck(**payload)))
    require(head == [(binding, len(found), _tip(found))], "ACK_HEAD")
    require(type(retained) is tuple and len(retained) in (len(expected) - 1, len(expected))
            and len(retained) <= len(found), "ACK_PREFIX")
    for kept, actual in zip(retained, found[:len(retained)], strict=True):
        require(type(kept) is Receipt and type(kept.claim_xid) is int
                and _bound(kept.message, actual.message) and kept == actual, "ACK_PREFIX")
    return tuple(found)


@dataclass(frozen=True)
class Receiver:
    """Use the parent's original pending cursor and independently read predecessors."""

    connect: Callable
    t4: T4
    pending: Cursor
    retained: tuple[Receipt, ...]
    final_checkpoint: Checkpoint | None = None

    def deliver(self, message: ConsumptionAck) -> Receipt:
        """Local AckSender callback. A duplicate can only return its original receipt."""
        root = _root(self.t4)
        if getattr(self.t4, "parts", None) == "S24":
            # D1 must already have been confirmed before cancellation. Never
            # backfill an old slot at a later cut, including the W11 barrier.
            require(type(self.pending) is Cursor and integer(self.pending.received, 1)
                    and self.pending.received <= 4 and self.final_checkpoint is None
                    and type(self.t4.s24_extensions) is tuple
                    and len(self.t4.s24_extensions) == (0 if self.pending.received == 1 else 2),
                    "ACK_S24_PHASE")
        with _transaction(root, "rw") as db:
            expected = _evidence(self.connect, self.t4, self.pending, self.final_checkpoint)
            original, claim = expected[-1]
            require(_bound(message, original), "ACK_BINDING")
            prior = _load(db, original.binding, expected, self.retained)
            if len(prior) == original.n:
                return prior[-1]
            receipt = Receipt(os.urandom(16).hex(), claim, message)
            db.execute("INSERT INTO receipts VALUES (?,?,?,?,?)",
                       (original.n, original.operation_id, receipt.receipt_id, str(claim), _wire(message)))
            changed = db.execute("""UPDATE guard.head SET n=?, tip=?
                                    WHERE binding=? AND n=? AND tip=?""",
                                 (original.n, _tip((*prior, receipt)), original.binding,
                                  len(prior), _tip(prior)))
            require(changed.rowcount == 1, "ACK_HEAD")
        return receipt

    def read(self) -> tuple[Receipt, ...]:
        """Fresh read-only lookup after either a return or uncertainty. Never fill gaps."""
        root = _root(self.t4)
        expected = _evidence(self.connect, self.t4, self.pending, self.final_checkpoint)
        if getattr(self.t4, "parts", None) == "S24":
            # The last row may be unknown after a lost return at the sending cut.
            # Past it, keep the whole previously confirmed prefix outside both stores.
            if self.final_checkpoint is not None or (self.t4.s24_extensions and len(expected) == 1):
                require(type(self.retained) is tuple and len(self.retained) == len(expected), "ACK_PREFIX")
        with _transaction(root, "ro") as db:
            receipts = _load(db, self.pending.binding, expected, self.retained)
        require(len(receipts) == self.pending.received, "ACK_UNCONFIRMED")
        return receipts
