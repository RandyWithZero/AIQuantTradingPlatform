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


@dataclass(frozen=True)
class Terminal:
    """Independent reads for this one-order source. None means unavailable."""
    instance: str
    generation: str
    ref: str
    outcomes: tuple | None
    positions: tuple | None
    orders: tuple | None
    mappings: tuple | None

    def empty_for(self, instance, generation, ref):
        return (self.instance == instance and self.generation == generation and self.ref == ref
                and self.outcomes == self.positions == self.orders == self.mappings == ())


@dataclass(frozen=True)
class JournalHead:
    instance: str
    generation: str
    ref: str
    position: int
    prefix: str


def verify_append(before, after, ticket, records):
    """Exactly one new barrier under the source lock, even after a local rollback."""
    for head in (before, after):
        require(type(head) is JournalHead and positive(head.position)
                and head.instance == ticket["instance"] and head.generation == ticket["generation"]
                and head.ref == ticket["ref"], "UNBOUND_HEAD")
    require(before.position + 1 == after.position == len(records)
            and before.prefix == digest(records[:-1]) and after.prefix == digest(records),
            "NEW_BARRIER_REQUIRED")


def callback_bounds(deliveries, count, revision, watermark):
    """Delivery keys are decimal strings. JSON object order is not receipt order."""
    require(len(deliveries) == count, "MISSING_DELIVERY")
    bounds = {}
    previous_version = previous_watermark = 0
    for seq in range(1, count + 1):
        item = deliveries[str(seq)]
        version, w = item["revision"], item["watermark"]
        require(positive(version) and previous_version < version < revision
                and type(w) is int and previous_watermark <= w <= watermark,
                "INVALID_DELIVERY_BOUND")
        fill = item["callback"]["fill"]
        x = fill["execution_id"]
        require(identifier(x), "UNBOUND_EXECUTION")
        first = bounds.setdefault(x, (version, w, digest(fill)))
        require(first[2] == digest(fill), "EXECUTION_CONFLICT")
        previous_version, previous_watermark = version, w
    return bounds


def acceptance(result, ticket):
    require(type(result) is Acceptance and digest(result.ticket) == digest(ticket)
            and identifier(result.order_id) and positive(result.position)
            and result.position == 7, "ACCEPTANCE_MISSING")
    return asdict(result)


def verify_cut(snapshot, original, accepted, revision, prior, bounds):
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
    last_barrier = last_position = 0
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
            last_position = i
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
            if identity in bounds:
                version, watermark, fingerprint = bounds[identity]
                # Revisions never decrease. If any earlier barrier covered the
                # first hint for X, the latest preceding barrier did so too.
                require(last_position <= watermark or last_barrier < version,
                        "CALLBACK_BEFORE_MATCH")
                require(digest(body) == fingerprint, "CALLBACK_MISMATCH")
            shares += qty
            spent += price * qty
            fills[identity] = body
        else:
            require(kind == "STATUS" and identity == order_id and status == "OPEN"
                    and body in ("CANCELLED", "EXPIRED", "FILLED", "REJECTED"), "INVALID_STATUS")
            status = body
    require(records[-1]["kind"] == "BARRIER" and last_barrier == revision
            and w > accepted["position"], "NEW_BARRIER_REQUIRED")
    require(bounds.keys() <= fills.keys(), "CALLBACK_MISMATCH")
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
