"""H7 finite oracle. Source is an independent trusted fixture, packet is untrusted."""
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal

from simulator import SCOPE
from test_vectors import CHAIN, EVENT, digest


@dataclass
class Source:
    # Committed journal positions from genesis, in commit order, including the barrier.
    committed: tuple
    outcome_at: int
    barrier: int
    watermark: int
    revision: int
    outcome: tuple
    matches: list
    totals: dict
    status: str
    generation: str = "journal-1"
    corrections: tuple = ()
    snapshot: str = "snap1"

    def packet(self):
        """Canonical one-row pages, with explicit empty streams and ordered page digests."""
        context = dict(version=1, scope=SCOPE, generation=self.generation, snapshot=self.snapshot,
                       query="whole-account-from-genesis", barrier=self.barrier,
                       revision=self.revision, watermark=self.watermark)
        state, ticket = self.outcome
        terminal = dict(position=self.outcome_at, state=state, binding=asdict(ticket))
        streams = dict(outcomes=[terminal], orders=[] if state == "SEALED_UNACCEPTED" else [
            dict(ref=ticket.ref, order="O1", status=self.status, cumulative=self.totals["qty"],
                 leaves=self.totals["leaves"])], fills=self.matches,
            corrections=list(self.corrections), positions=[["SYNTH", self.totals["qty"]]],
            balances=[["USD", self.totals["cash"]]], unsettled=[["USD", self.totals["unsettled"]]])
        pages, counts = [], {}
        for name, rows in streams.items():
            size = max(1, len(rows))
            counts[name] = (size, len(rows))
            for i in range(size):
                pages.append(dict(context, stream=name, index=i, rows=rows[i:i + 1],
                                  next=i + 1 if i + 1 < size else None))
        return deepcopy((dict(context, counts=counts, hashes=list(map(digest, pages))), pages))


def verified(book, source, packet):
    # Reconstruct the exact canonical packet from the pinned source, never trust a self-hash.
    if (not book.outcome or source.outcome != book.outcome or book.inbox
            or book.outcome[1] != book.attempt or book.consumed_by != book.attempt.attempt_id
            or source.outcome_at != book.outcome_at
            or source.generation != "journal-1" or source.revision != book.revision
            or source.corrections or not source.snapshot
            or not 0 < source.outcome_at < source.barrier <= source.watermark
            or source.watermark < book.watermark
            or source.watermark != len(source.committed)
            or any(n != pos for pos, n in enumerate(source.committed, 1))
            or digest(packet) != digest(source.packet())):
        return False
    ticket = book.attempt
    order = book.intents.get(ticket.key)
    if (order != book.trusted[1]["payload"] or ticket.grant != book.grant or book.grant != book.issued
            or ticket.order_hash != order["intent_hash"]):
        return False
    sealed = book.outcome[0] == "SEALED_UNACCEPTED"
    if sealed:
        if source.status != "ABSENT" or book.orders or book.mapped or source.matches or book.fills:
            return False
    else:
        book.mapped.update(book.orders)
        if not book._linked() or source.status not in ("OPEN", "REJECTED", "CANCELLED", "FILLED"):
            return False
    unresolved = set(book.disputes) - {x for _, x in book.fills}
    seen, matches = set(), set()
    previous = source.outcome_at
    for item in source.matches:
        row = item["economics"]
        # Independent log positions, not E/M aliases fabricated for the original callback.
        if (not item["match"] or item["match"] in matches
                or not previous < item["position"] < source.barrier
                or item["order"] != "O1" or item["binding"] != asdict(ticket)
                or row["execution_id"] in seen or row["event_kind"] != "FILL"
                or row["intent_id"] != ticket.ref or row["client_order_ref"] != ticket.ref
                or not valid_economics(row)
                or (unresolved and row["execution_id"] not in unresolved
                    and (row["source"], row["execution_id"]) not in book.fills)
                or book.disputes.get(row["execution_id"], row) != row
                or book._book(row) not in ("BOOKED", "DUPLICATE")):
            return False
        matches.add(item["match"])
        seen.add(row["execution_id"])
        previous = item["position"]
    if {x for _, x in book.fills} != seen:
        return False
    leaves = int(order["qty"]) - book.shares
    if source.status == "REJECTED" and seen:
        return False
    if not sealed and (source.status == "FILLED") != (leaves == 0):
        return False
    expected = dict(qty=book.shares, leaves=0 if sealed else leaves,
                    cash=str(book.cash), unsettled="0.00")
    held = Decimal("0.00") if book.releases else leaves * Decimal(order["limit_price"])
    cost, quantity = Decimal("0.00"), 0
    for key, row in book.fills.items():
        qty = int(row["qty_delta"])
        debit = qty * Decimal(row["price"])
        if book.batches.get(key) != (debit, -debit):
            return False
        cost += debit
        quantity += qty
    if (source.totals != expected or book.reserved != held or book.cash + cost != 1000
            or book.allocations.get(ticket.reservation_id) != int(order["qty"]) * Decimal(order["limit_price"])
            or set(book.batches) != set(book.fills)
            or quantity != book.shares or leaves < 0):
        return False
    if sealed or source.status in ("REJECTED", "CANCELLED"):
        if ticket.reservation_id not in book.releases:
            book.releases.add(ticket.reservation_id)
            book.reserved = Decimal("0.00")
            book.audit.append(("RELEASE", ticket.reservation_id, source.watermark))
    book.watermark = source.watermark
    book.audit.append(("H7", digest(packet), source.watermark))
    return True


def valid_economics(row):
    """Apply the FILL payload schema to log economics, without persisting transport IDs."""
    template = CHAIN[4]
    payload = template["payload"]
    if "report_id" in row or "source_sequence" in row:
        return False
    projection = dict(row, report_id=payload["report_id"], source_sequence=payload["source_sequence"])
    return EVENT.is_valid(dict(template, payload=projection))


def reconcile(book, source, packet, *, abort=False):
    """Atomic H7 + T4. On any failure drop tentative changes, retain the freeze."""
    book.unknown()
    if source is None or packet is None:
        return "HOLD"
    tx = deepcopy(book)
    try:
        if not verified(tx, source, packet):
            return "HOLD"
    except (KeyError, TypeError, ValueError, IndexError):
        return "HOLD"
    if abort:
        raise RuntimeError("H5 before commit")
    book.__dict__.update(tx.__dict__)
    return "MATCHED"
