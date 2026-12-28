"""Independent original callback and delivery checks for QA-03 split fills."""

from dataclasses import dataclass
from hashlib import sha256

from backend.core.contracts import decode, digest

from .evidence import integer, require
from .gateway import Callback
from .source import Checkpoint, read_committed


# Use source sequence, never position. P1, PARTIAL and the S24 cancellation
# notification all reference position 8.
_ORDER = {"S11": (2, 2, 4, 4, 2), "S12": (4, 1, 2, 5, 3), "S24": (2, 5, 4, 3)}
_STATUS = {1: "ACK", 3: "PARTIAL", 5: "FILLED"}
_FILLS = {2: ("qa-p1", "4"), 4: ("qa-p2", "6")}
_CANCEL_STATUS = {1: "ACK", 3: "PARTIAL", 4: "CANCEL_PENDING", 6: "FILLED"}
_CANCEL_FILLS = {2: ("qa-p1", "4"), 5: ("qa-p2", "6")}


@dataclass(frozen=True)
class Delivery:
    n: int
    sequence: int
    callback: Callback
    verdict: str

    def verify_callback(self, actual):
        require(type(actual) is Callback and type(actual.raw) is bytes
                and type(actual.callback_id) is str and integer(actual.position, 1)
                and actual == self.callback, "PART_ACK_CALLBACK")

    def verify_audit(self, audit):
        cb = self.callback
        event = decode(cb.raw, "ExecutionReport")
        p = event["payload"]
        op = digest([audit["binding_hash"], self.n, cb.callback_id, sha256(cb.raw).hexdigest()])
        require(integer(audit["received_sequence"], 1) and audit["received_sequence"] == self.n
                and audit["transaction_id"] == op and audit["result"] == self.verdict
                and audit["callback_id"] == cb.callback_id and audit["event_hash"] == digest(event)
                and audit["source_sequence"] == str(self.sequence)
                and audit["event_id"] == event["event_id"] and audit["report_id"] == p["report_id"]
                and audit["action"] == p["event_kind"] and audit["execution_id"] == p.get("execution_id")
                and (audit["batch"] is None) == (self.verdict != "BOOKED"), "PART_ACK_AUDIT")
        return p.get("execution_id")


def check_parts(t4):
    case = t4.parts
    require(getattr(t4, "ledger_only", None) is False, "PART_ACK_JOINT_REQUIRED")
    require(type(case) is str and case in _ORDER and t4.recovery is None
            and t4.execution_id == _FILLS[_ORDER[case][0]][0]
            and callable(getattr(t4, "part_callbacks", None)), "PART_ACK_CONTEXT")


def verify_postings(plan, view):
    """The joint reader owns OMS verification. Bind its cumulative batches to these deliveries."""
    n = len(view.receipts)
    require(1 <= n <= len(plan), "PART_ACK_ORDINAL")
    booked = [d for d in plan[:n] if d.verdict == "BOOKED"]
    require(len(view.postings) == len(booked), "PART_ACK_POSTINGS")
    for item, posting in zip(booked, view.postings, strict=True):
        payload = decode(item.callback.raw, "ExecutionReport")["payload"]
        key, qty = payload["execution_id"], payload["qty_delta"]
        require(posting.n == item.n and posting.execution_id == key
                and posting.transaction_id == view.receipts[item.n - 1]["transaction_id"]
                and posting.consumed_cents == int(qty) * 1000, "PART_ACK_POSTINGS")
    require(view.posting == (view.postings[-1] if booked[-1].n == n else None),
            "PART_ACK_POSTINGS")


def _complete_cut(t4, final_checkpoint):
    checkpoint = t4.checkpoint
    require(type(checkpoint) is Checkpoint and integer(checkpoint.revision)
            and checkpoint.revision == 3, "PART_ACK_CONTEXT")
    ticket = t4.origin.attempt
    cut = read_committed(t4.root, t4.config, t4.origin, t4.resolve, "oms", ticket.ref,
                         retained=(checkpoint,))
    if final_checkpoint is None:
        require(cut.checkpoint == checkpoint and len(cut.records) == 10, "PART_ACK_SOURCE")
    else:
        require(type(final_checkpoint) is Checkpoint and integer(final_checkpoint.revision)
                and final_checkpoint.revision == 4 and cut.checkpoint == final_checkpoint
                and len(cut.records) == 11 and cut.records[-1]["kind"] == "BARRIER",
                "PART_ACK_BARRIER")
    require(len(cut.callbacks) == 5 and cut.outcome.state == "ACCEPTED"
            and cut.callbacks[0] == cut.outcome.response
            and tuple(r["kind"] for r in cut.records[6:10]) == ("OUTCOME", "MATCH", "MATCH", "STATUS")
            and cut.records[9]["content"]["status"] == "FILLED", "PART_ACK_SOURCE")
    return cut


def _cancel_cut(t4, final_checkpoint):
    """Check each retained prefix, including the callback-only cancel at revision 3."""
    first, extensions = t4.s24_callbacks, t4.s24_extensions
    require(type(first) is tuple and len(first) == 3 and type(extensions) is tuple
            and len(extensions) <= 2, "PART_ACK_CONTEXT")
    pins = (t4.checkpoint, *extensions)
    if final_checkpoint is not None:
        require(len(pins) == 3, "PART_ACK_BARRIER")
        pins += (final_checkpoint,)
    for revision, pin in enumerate(pins, 2):
        require(type(pin) is Checkpoint and integer(pin.revision) and pin.revision == revision
                and type(pin.tip) is str and len(pin.tip) == 64, "PART_ACK_CONTEXT")

    # read_committed verifies each pin against the actual frame chain. All reads must
    # return the same entire cut. No projected or subsequently supplied P1 baseline.
    def read(pin):
        return read_committed(t4.root, t4.config, t4.origin, t4.resolve, "oms",
                              t4.origin.attempt.ref, retained=(pin,))

    cut = read(pins[0])
    require(cut.checkpoint == pins[-1] and all(read(pin) == cut for pin in pins[1:-1]),
            "PART_ACK_SOURCE")
    rows, count = {2: (8, 3), 3: (8, 4), 4: (10, 6), 5: (11, 6)}[pins[-1].revision]
    require(len(cut.callbacks) == count and cut.outcome.state == "ACCEPTED"
            and cut.callbacks[0] == cut.outcome.response
            and tuple(row["kind"] for row in cut.records) == (("MARKER",) * 6 + (
                "OUTCOME", "MATCH", "MATCH", "STATUS", "BARRIER"))[:rows]
            and (rows < 10 or cut.records[9]["content"]["status"] == "FILLED"), "PART_ACK_SOURCE")
    for original, actual in zip(first, cut.callbacks[:3], strict=True):
        require(type(original) is Callback and type(original.raw) is bytes
                and type(original.callback_id) is str and integer(original.position, 1)
                and original == actual, "PART_ACK_PREFIX")
    return cut


def originals(t4, case, final_checkpoint=None):
    """Project only deliveries available at the current retained source cut."""
    require(type(case) is str and case in _ORDER, "PART_ACK_CONTEXT")
    if case == "S24":
        cut = _cancel_cut(t4, final_checkpoint)
        positions, fills, statuses = (7, 8, 8, 8, 9, 10), _CANCEL_FILLS, _CANCEL_STATUS
        order = _ORDER[case] if len(cut.callbacks) == 6 else (2,)
    else:
        cut = _complete_cut(t4, final_checkpoint)
        positions, fills, statuses = (7, 8, 8, 9, 10), _FILLS, _STATUS
        order = _ORDER[case]
    decision = decode(t4.origin.decision, "RiskDecision")
    identities = []
    for seq, cb in enumerate(cut.callbacks, 1):
        event = decode(cb.raw, "ExecutionReport")
        p = event["payload"]
        require(cb.position == positions[seq - 1] and p["source_sequence"] == str(seq)
                and event["trace_id"] == decision["trace_id"]
                and event["correlation_id"] == decision["correlation_id"], "PART_ACK_IDENTITY")
        identities.append((cb.callback_id, event["event_id"], p["report_id"]))
        if seq in fills:
            require(p["event_kind"] == "FILL" and (p["execution_id"], p["qty_delta"]) == fills[seq]
                    and (p["price"], p["fee"]) == ("10.00", "0.00")
                    and cut.records[cb.position - 1]["content"]["order"] == cut.outcome.order_id,
                    "PART_ACK_FILL")
        else:
            require(p["event_kind"] == "STATUS" and "execution_id" not in p
                    and p["status"] == statuses[seq], "PART_ACK_STATUS")
    require(all(len(set(column)) == len(cut.callbacks) for column in zip(*identities, strict=True)),
            "PART_ACK_IDENTITY")
    seen, plan = set(), []
    for n, seq in enumerate(order, 1):
        verdict = "DUPLICATE" if seq in seen else "BOOKED"
        if seq in statuses:
            verdict = "STATUS"
        plan.append(Delivery(n, seq, cut.callbacks[seq - 1], verdict))
        seen.add(seq)
    return tuple(plan)


def deliveries(t4, final_checkpoint=None):
    """Bind the actual T4 delivery order to the independently read source."""
    check_parts(t4)
    plan = originals(t4, t4.parts, final_checkpoint)
    ordered = t4.part_callbacks(final_checkpoint=final_checkpoint)
    require(type(ordered) is tuple and len(ordered) == len(plan), "PART_ACK_CALLBACK")
    for delivery, actual in zip(plan, ordered, strict=True):
        delivery.verify_callback(actual)
    return plan
