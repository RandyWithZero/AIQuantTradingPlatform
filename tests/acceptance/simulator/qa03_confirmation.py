"""Keep the original pending cursors and callback plan outside both ACK stores."""

from dataclasses import asdict
from functools import partial
from hashlib import sha256

from backend.core.ack import AckSender, Attempt, ConsumptionAck
from backend.core.contracts import decode
from backend.simulator.consumption import Receipt, Receiver, enroll
from tests.acceptance.simulator.qa03_v1 import emit
from tests.oms.conftest import connect


def same_message(actual, original):
    # Dataclass equality alone accepts True and 1.0 for the first ordinal.
    return (type(actual) is ConsumptionAck and type(original) is ConsumptionAck
            and type(actual.scope) is tuple and all(type(k) is str for k in actual.scope)
            and all(type(value) is type(getattr(original, k)) for k, value in vars(actual).items())
            and actual == original)


def check_return(attempt, receipt):
    if type(attempt) is not Attempt or attempt.returned is not True:
        raise ValueError("ACK_NOT_RETURNED")
    reply = attempt.response
    if not (attempt.receiver_status == "UNKNOWN" and type(reply) is Receipt
            and reply is not receipt and reply.message is not receipt.message
            and type(reply.receipt_id) is str and type(reply.claim_xid) is int
            and reply.receipt_id == receipt.receipt_id and reply.claim_xid == receipt.claim_xid
            and same_message(attempt.message, receipt.message)
            and same_message(reply.message, receipt.message)):
        raise ValueError("ACK_RETURN_MISMATCH")


class Confirmations:
    def __init__(self, schema, transport=None):
        self.schema = schema
        self.connect = partial(connect, schema)
        self.transport = transport
        self.t4 = None
        self.pending = ()
        self.attempts = []
        self.kept = ()
        self.observed = None
        self.parts_plan = ()

    def start(self, t4, initial, *, originals=None):
        assert self.t4 is None
        case = getattr(t4, "parts", None)
        if case is not None:
            from tests.acceptance.simulator.qa03_s11_s12 import ORDER, RESULTS
            assert t4.ledger_only is False and type(originals) is tuple and len(originals) == 5
            callbacks = tuple(originals[seq - 1] for seq in ORDER[case])
            assert callbacks == t4.part_callbacks()
            self.parts_plan = tuple(zip(callbacks, RESULTS[case], strict=True))
        else:
            assert originals is None
        self.t4 = t4
        enroll(self.connect, t4, initial)

    def require_prefix(self, count):
        assert len(self.kept) == len(self.pending) == len(self.attempts) == count
        assert len({r.receipt_id for r in self.kept}) == len({p.operation_id for p in self.pending}) == count
        for pending, attempt, receipt in zip(self.pending, self.attempts, self.kept, strict=True):
            check_return(attempt, receipt)
            assert receipt.message.operation_id == pending.operation_id

    def retain(self, pending):
        self.require_prefix(pending.applied)
        assert pending.received == pending.applied + 1
        assert type(pending.operation_id) is str and pending.operation_id
        assert pending.operation_id not in {p.operation_id for p in self.pending}
        self.pending += (pending,)

    def _read(self, pending, tip=None):
        # No sender result, message or returned receipt is passed to this read.
        rows = Receiver(self.connect, self.t4, pending, self.kept, final_checkpoint=tip).read()
        assert len(rows) == pending.received
        assert len({r.receipt_id for r in rows}) == len({r.claim_xid for r in rows}) == len(rows)
        for n, (mark, row) in enumerate(zip(self.pending, rows, strict=True), 1):
            message = row.message
            assert type(row) is Receipt and type(row.claim_xid) is int
            assert type(message.n) is int and message.n == n == mark.received
            assert message.operation_id == mark.operation_id
            assert message.intake_xid == mark.intake_xids[-1]
            if self.parts_plan:
                cb, verdict = self.parts_plan[n - 1]
                ticket = self.t4.origin.attempt
                payload = decode(cb.raw, "ExecutionReport")["payload"]
                expected = ConsumptionAck(
                    ticket.scope, self.t4.origin.generation, mark.binding, ticket.ref,
                    ticket.attempt_id, ticket.reservation_id, payload.get("execution_id"),
                    cb.callback_id, cb.position, sha256(cb.raw).hexdigest(), n,
                    mark.intake_xids[-1], mark.operation_id, verdict)
                assert same_message(message, expected)
            else:
                assert message.verdict == ("BOOKED" if n == 1 else "DUPLICATE")
        return rows

    def before_replay(self, count):
        self.require_prefix(count)
        if count:
            # Reopen the receiver before requesting the next original callback.
            assert self._read(self.pending[-1]) == self.kept

    def confirm(self, audit):
        pending = self.pending[-1]
        n = pending.received
        assert len(self.attempts) == len(self.kept) == n - 1
        assert audit["transaction_id"] == pending.operation_id and audit["received_sequence"] == n
        inbox = Receiver(self.connect, self.t4, pending, self.kept)
        deliver = inbox.deliver if self.transport is None else partial(self.transport, inbox)
        sender = AckSender(self.connect, deliver)
        self.observed = None
        try:
            result = sender.send(self.t4, pending)
        except BaseException as first:
            # A durable receipt can survive a lost return. It cannot clear the stop.
            self.attempts.append(sender.attempt)
            try:
                self.observed = self._read(pending)
            except BaseException as lookup:
                first.add_note(f"ACK readback unavailable: {type(lookup).__name__}")
            self._report_failure(first)
            raise

        self.attempts.append(sender.attempt)
        try:
            self.observed = self._read(pending)
            assert result is sender.attempt
            check_return(result, self.observed[-1])
            assert self.observed[-1].message.verdict == audit["result"]
        except BaseException as first:
            self._report_failure(first)
            raise
        self._report(matched=True)
        self.kept = self.observed

    def _report_failure(self, first):
        try:
            self._report(matched=False)
        except BaseException as report:
            first.add_note(f"ACK reporting failed: {type(report).__name__}")

    def _report(self, *, matched):
        attempt = self.attempts[-1]
        response = attempt.response if attempt and attempt.returned else None
        emit("consumption_ack", ordinal=len(self.pending), attempted=attempt is not None,
             operation_id=self.pending[-1].operation_id, matched=matched,
             returned=attempt.returned if attempt else False,
             response=asdict(response) if type(response) is Receipt else response,
             receiver=asdict(self.observed[-1]) if self.observed else "UNKNOWN")

    def after_exit(self, count, tip):
        self.require_prefix(count)
        rows = self._read(self.pending[-1], tip)
        assert rows == self.kept
        emit("consumption_ack_after_exit", checkpoint=asdict(tip),
             receipts=[asdict(row) for row in rows])
