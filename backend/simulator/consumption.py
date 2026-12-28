"""Local S01/S02 consumption ACK inbox. No transport, settlement or retry."""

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
from .source import Checkpoint, _transaction


@dataclass(frozen=True)
class Receipt:
    receipt_id: str
    claim_xid: int
    message: ConsumptionAck


def _root(t4):
    require(type(t4) is T4 and type(t4.config) is Config, "ACK_CONTEXT")
    t4.config.check()
    require(t4.execution_id == "qa-e1" and type(t4.checkpoint) is Checkpoint,
            "ACK_CONTEXT")
    return t4.root.absolute() / "consumption"


def enroll(connect, t4, initial):
    """Only immediately after T4.initialize, before the first intake."""
    root = _root(t4)
    require(type(initial) is Cursor and integer(initial.received) and integer(initial.applied)
            and initial == Cursor(initial.binding, 0, 0),
            "ACK_INITIAL")
    with closing(connect()) as db:
        require(db.autocommit and not observe(db, t4, initial).receipts
                and not db.execute("SELECT n FROM t4_ack_slot").fetchall(), "ACK_INITIAL")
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
        view = observe(reader, t4, current, final_checkpoint=final_checkpoint)
        # Plain SELECT: the sender holds the claimed slot FOR UPDATE until
        # deliver returns. This reader never attempts to acquire that lock.
        slots = reader.execute("""SELECT n,operation_id,claimed_xid::text,xmin::text
                                  FROM t4_ack_slot ORDER BY n""").fetchall()
    require(len(slots) == len(view.receipts) == current.received, "ACK_SLOTS")
    _, fill = t4._source(final_checkpoint)
    t = t4.origin.attempt
    expected = []
    for n, (audit, slot) in enumerate(zip(view.receipts, slots, strict=True), 1):
        op = audit["transaction_id"]
        xid = slot[2]
        require(slot[:2] == (n, op) and xid is not None and 0 < int(xid) < 2**64
                and slot[3] == str(int(xid) & 0xffffffff), "ACK_CLAIM")
        message = ConsumptionAck(t.scope, t4.origin.generation, current.binding, t.ref,
                                 t.attempt_id, t.reservation_id, t4.execution_id, fill.callback_id,
                                 fill.position, sha256(fill.raw).hexdigest(), n,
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
        with _transaction(root, "ro") as db:
            receipts = _load(db, self.pending.binding, expected, self.retained)
        require(len(receipts) == self.pending.received, "ACK_UNCONFIRMED")
        return receipts
