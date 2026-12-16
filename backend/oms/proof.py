"""Verify one fresh whole-account cut before handing any fills to Core."""

from dataclasses import asdict, dataclass

from backend.data.outbox import digest
from backend.simulator.proof import Snapshot

from .market import identifier, positive, require


@dataclass(frozen=True)
class Acceptance:
    ticket: dict
    order_id: str
    position: int


def acceptance(result, ticket):
    require(type(result) is Acceptance and digest(result.ticket) == digest(ticket)
            and identifier(result.order_id) and positive(result.position)
            and result.position == 7, "ACCEPTANCE_MISSING")
    return asdict(result)


def verify_cut(snapshot, original, accepted, revision, prior):
    """One page per stream in this small fixture. Verify independently of complete()."""
    require(type(snapshot) is Snapshot and snapshot.records and
            snapshot.watermark == len(snapshot.records), "PREFIX_INCOMPLETE")
    records = snapshot.records
    w = len(records)
    if prior:
        old = prior["records"]
        require(w > len(old) and digest(records[:len(old)]) == digest(old), "PREFIX_CHANGED")
    ticket = accepted["ticket"]
    ref, order_id = ticket["ref"], accepted["order_id"]
    binding = original["binding"]
    currency = binding["currency"]
    approved = original["approval"]
    context = dict(version=2, generation=approved["generation"], ticket=ticket,
                   revision=revision, barrier=w, watermark=w, prefix=digest(records))
    fills = {}
    status, shares, spent = "OPEN", 0, 0
    last_barrier = 0
    for i, row in enumerate(records, 1):
        require(set(row) == {"position", "kind", "identity", "content"}, "INVALID_RECORD")
        kind, identity, body = row["kind"], row["identity"], row["content"]
        if i < accepted["position"]:
            require(kind == "MARKER" and body is None, "INVALID_MARKER")
        elif i == accepted["position"]:
            require(kind == "ACCEPTED" and identity == ref
                    and digest(body) == digest(accepted), "WRONG_ORDER")
        elif kind == "BARRIER":
            # Local rollback may leave a source barrier for this same revision.
            # A retry still has to extend the prefix and pass current-source comparison.
            require(identity == ref and positive(body) and last_barrier <= body <= revision,
                    "BARRIER_MISMATCH")
            last_barrier = body
        elif kind == "MATCH":
            require(status == "OPEN" and identifier(identity) and identity not in fills,
                    "EXECUTION_CONFLICT")
            qty, price = body["qty_delta"], body["price_minor"]
            require(positive(qty) and positive(price) and qty % binding["qty_step"] == 0
                    and price % binding["tick_minor"] == 0 and price <= original["limit"]
                    and qty + shares <= original["qty"], "INVALID_FILL")
            expected = dict(ticket=ticket, order_id=order_id, execution_id=identity,
                            position=i, side="BUY", unit="SHARE", currency=currency,
                            price_minor=price, qty_delta=qty, fee_minor=0)
            require(digest(body) == digest(expected), "FILL_MISMATCH")
            shares += qty
            spent += price * qty
            fills[identity] = body
        else:
            require(kind == "STATUS" and identity == order_id and status == "OPEN"
                    and body in ("CANCELLED", "EXPIRED", "FILLED", "REJECTED"), "INVALID_STATUS")
            status = body
    require(records[-1]["kind"] == "BARRIER" and last_barrier == revision
            and w > accepted["position"], "NEW_BARRIER_REQUIRED")
    leaves = original["qty"] - shares
    require((leaves == 0) == (status == "FILLED") and (status != "REJECTED" or not shares),
            "TERMINAL_MISMATCH")
    streams = dict(outcomes=[accepted], orders=[dict(order_id=order_id, ref=ref, status=status,
                                                    cumulative=shares, leaves=leaves)],
                   fills=list(fills.values()), corrections=[],
                   positions=[[original["request"]["route"], shares]],
                   balances=[[currency, approved["cash_minor"] - spent]], unsettled=[[currency, 0]])
    pages = [dict(context, stream=name, rows=rows, index=0, next=None)
             for name, rows in streams.items()]
    manifest = dict(context, hashes=[digest(page) for page in pages])
    require(digest(snapshot.pages) == digest(pages) and digest(snapshot.manifest) == digest(manifest),
            "INCOMPLETE_CUT")
    return status, fills, leaves * original["limit"]
