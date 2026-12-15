"""H7 proof v2. The independent journal and its projections must agree across reads."""
from copy import deepcopy
from dataclasses import asdict, dataclass
from decimal import Decimal

from simulator import Hold, SCOPE, callback_bounds, position
from test_vectors import CHAIN, EVENT, digest


QUERY = "whole-account-from-genesis"
STREAMS = ("outcomes", "orders", "fills", "corrections", "positions", "balances", "unsettled")
TERMINALS = {"CANCELLED", "REJECTED", "EXPIRED", "FILLED"}
RELEASING = (TERMINALS - {"FILLED"}) | {"ABSENT"}


@dataclass(frozen=True)
class ReleaseProof:
    reservation_id: str
    original: Decimal
    leaves: int
    amount: Decimal
    status: str
    watermark: int


def release_proof(book, order, status, watermark):
    limit = Decimal(order["limit_price"])
    qty = int(order["qty"])
    leaves = qty - book.shares  # ABSENT has no source order, but the full local hold.
    return ReleaseProof(book.attempt.reservation_id, qty * limit, leaves, leaves * limit,
                        status, watermark)


def previously_released(book, order):
    """Check the old state before staging a new confirmation or changing any fills."""
    terminal = {digest((key, asdict(pin))): pin for key, pin in book.confirmations.items()
                if pin.status in RELEASING}
    rows = [i for i, entry in enumerate(book.audit) if entry[0] == "RELEASE"]
    if type(book.releases) is not set:
        raise Hold("INVALID_RELEASE")
    if not terminal:
        if rows or book.releases or book.release_proof is not None:
            raise Hold("ORPHAN_RELEASE")
        return False
    # Use the original audit order even when multiple snapshot IDs share one cut.
    index = next((i for i, row in enumerate(book.audit)
                  if row[0] == "H7" and row[1] in terminal), None)
    if index is None or rows != [index + 1]:
        raise Hold("INVALID_RELEASE")
    pin = terminal[book.audit[index][1]]
    proof = release_proof(book, order, pin.status, pin.watermark)
    rid = proof.reservation_id
    if (book.releases != {rid} or book.release_proof != proof or book.reserved != 0
            or proof.amount <= 0 or book.allocations != {rid: proof.original}
            or book.audit[index + 1] != ("RELEASE", rid, pin.watermark)):
        raise Hold("INVALID_RELEASE")
    return True


@dataclass(frozen=True)
class Confirmation:
    watermark: int
    revision: int
    manifest: str
    business: str
    prefix: str
    status: str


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

    version: int = 2
    scope: tuple = SCOPE
    query: str = QUERY
    page_size: int = 1
    status_at: int | None = None
    records: tuple = ()
    applied: dict | None = None
    anchor: str | None = None

    def streams(self):
        state, ticket = self.outcome
        terminal = dict(position=self.outcome_at, state=state, binding=asdict(ticket))
        return dict(outcomes=[terminal], orders=[] if state == "SEALED_UNACCEPTED" else [
            dict(ref=ticket.ref, order="O1", status=self.status, status_at=self.status_at,
                 cumulative=self.totals["qty"], leaves=self.totals["leaves"])],
            fills=self.matches, corrections=list(self.corrections),
            positions=[["SYNTH", self.totals["qty"]]], balances=[["USD", self.totals["cash"]]],
            unsettled=[["USD", self.totals["unsettled"]]])

    def context(self):
        return dict(version=self.version, scope=self.scope, generation=self.generation,
                    snapshot=self.snapshot, query=self.query, barrier=self.barrier,
                    revision=self.revision, watermark=self.watermark, prefix=self.anchor,
                    applied=self.applied)

    def packet(self):
        """One deterministic layout per manifest. Empty streams have a terminal page."""
        context = self.context()
        streams = self.streams()
        pages, counts = [], {}
        for name, rows in streams.items():
            size = max(1, (len(rows) + self.page_size - 1) // self.page_size)
            counts[name] = (size, len(rows))
            for i in range(size):
                start = i * self.page_size
                pages.append(dict(context, stream=name, index=i, rows=rows[start:start + self.page_size],
                                  next=i + 1 if i + 1 < size else None))
        return deepcopy((dict(context, counts=counts, hashes=list(map(digest, pages))), pages))


def journal_matches(book, source, first):
    """Check typed records from the source index, including all older barriers and fills."""
    s = source
    if not all(position(n) for n in (book.outcome_at, s.outcome_at, s.barrier, s.watermark)):
        raise Hold("INVALID_POSITION")
    if not s.outcome_at == book.outcome_at < s.barrier <= s.watermark:
        raise Hold("INVALID_BARRIER")
    if any(s.revision > c.revision and s.barrier <= c.watermark
           for c in book.confirmations.values()):
        raise Hold("NEW_BARRIER_REQUIRED")
    if len(s.committed) != s.watermark or len(s.records) != s.watermark:
        raise Hold("INCOMPLETE_PREFIX")
    if digest(s.records) != s.anchor:
        raise Hold("MISSING_OR_CHANGED_INDEX")
    if digest(s.applied) != digest({k: (s.generation, s.watermark) for k in STREAMS}):
        raise Hold("PROJECTION_MISMATCH")

    binding = asdict(book.attempt)
    expected = {
        s.outcome_at: ("OUTCOME", book.attempt.ref, dict(state=book.outcome[0], binding=binding)),
        s.barrier: ("BARRIER", f"barrier-{s.barrier}",
                    dict(revision=book.revision, binding=binding, query=QUERY)),
    }
    last = s.outcome_at
    for item in s.matches:
        pos, match = item["position"], item["match"]
        if (not position(pos) or not last < pos <= s.watermark or pos == s.barrier
                or not isinstance(match, str) or not match.strip()):
            raise Hold("INVALID_MATCH_REFERENCE")
        x = item["economics"]["execution_id"]
        if x in book.absent_disputes:
            raise Hold("ABSENT_AT_PREVIOUS_CUT")
        expected[pos] = ("MATCH", match, item)
        last = pos
    if s.status in TERMINALS:
        if (not position(s.status_at) or not last < s.status_at <= s.watermark
                or s.status_at == s.barrier):
            return False
        expected[s.status_at] = ("STATUS", "O1", dict(status=s.status, binding=binding))
    elif s.status_at is not None:
        return False

    covered, barrier_at = -1, 0
    for i, (pos, record) in enumerate(zip(s.committed, s.records), 1):
        if not position(pos) or pos != i or not isinstance(record, dict):
            raise Hold("INVALID_COMMIT_SEQUENCE")
        if i in expected:
            kind, identity, content = expected[i]
        elif record.get("kind") == "BARRIER":
            # A previous read remains part of this same append-only log.
            revision = record["content"]["revision"]
            if type(revision) is not int or not 0 <= revision <= book.revision or i <= s.outcome_at:
                return False
            kind, identity = "BARRIER", f"barrier-{i}"
            content = dict(revision=revision, binding=binding, query=QUERY)
        else:
            # No unprojected execution, correction, order or terminal record may hide here.
            kind, identity, content = "MARKER", f"marker-{i}", None
        if digest(record) != digest(dict(position=i, kind=kind, identity=identity, content=content)):
            raise Hold("WRONG_RECORD")
        if kind == "BARRIER":
            if content["revision"] < covered:
                raise Hold("BARRIER_REVISION_REGRESSED")
            covered, barrier_at = content["revision"], i
        elif kind == "MATCH":
            # Any earlier barrier covering this delivery proves the callback came first.
            x = content["economics"]["execution_id"]
            if x in first:
                revision, prior_cut = first[x]
                if barrier_at > prior_cut and revision <= covered:
                    raise Hold("CALLBACK_BEFORE_MATCH")
    return True


def verify_pages(source, packet):
    """Also check the layout supplied by the source, independently of its page generator."""
    manifest, pages = packet
    if (set(manifest["counts"]) != set(STREAMS)
            or manifest["hashes"] != [digest(page) for page in pages]):
        raise Hold("INCOMPLETE_MANIFEST")
    context = {k: v for k, v in manifest.items() if k not in ("hashes", "counts")}
    if digest(context) != digest(source.context()):
        raise Hold("PAGE_CONTEXT_MISMATCH")
    cursor = 0
    for stream, rows in source.streams().items():
        count, total = manifest["counts"][stream]
        if (not position(count) or count > len(pages) - cursor or type(total) is not int
                or total != len(rows) or (not rows and count != 1)):
            raise Hold("INVALID_PAGE_COUNT")
        collected = []
        for i in range(count):
            page = pages[cursor]
            cursor += 1
            values = page["rows"]
            expected = dict(context, stream=stream, index=i, rows=values,
                            next=i + 1 if i + 1 < count else None)
            if (digest(page) != digest(expected) or not isinstance(values, list)
                    or (rows and not values)):
                raise Hold("INVALID_PAGE")
            collected.extend(values)
        if digest(collected) != digest(rows):
            raise Hold("PROJECTION_CONTENT_MISMATCH")
    if cursor != len(pages):
        raise Hold("EXTRA_PAGE")


def consistent_history(book, source, manifest):
    """Check the last complete prefix on extension, and every previously used snapshot ID."""
    s = source
    lineage = (s.scope, s.generation, s.query)
    key = (*lineage, s.snapshot)
    current = Confirmation(s.watermark, s.revision, digest(manifest), digest(s.streams()),
                           s.anchor, s.status)
    if key in book.confirmations and book.confirmations[key] != current:
        raise Hold("SNAPSHOT_REBOUND")
    for previous_key, old in book.confirmations.items():
        if previous_key[:-1] != lineage or s.watermark < old.watermark:
            raise Hold("LINEAGE_OR_WATERMARK")
        if s.revision < old.revision:
            raise Hold("NEW_BARRIER_REQUIRED")
        if s.watermark == old.watermark and current.business != old.business:
            raise Hold("BUSINESS_CHANGED_AT_CUT")
        if digest(s.records[:old.watermark]) != old.prefix:
            raise Hold("PREFIX_REWRITTEN")
        if old.status not in ("OPEN", "ABSENT") and s.status != old.status:
            raise Hold("TERMINAL_REWRITTEN")
    book.confirmations[key] = current
    book.audit.append(("H7", digest((key, asdict(current))), s.watermark))
    return True


def verified(book, source, packet):
    # Work on the transaction copy only. Failed checks discard both evidence and accounting.
    if (not book.outcome or source.outcome != book.outcome
            or digest(asdict(source.outcome[1])) != digest(asdict(book.attempt))
            or book.outcome[1] != book.attempt or book.consumed_by != book.attempt.attempt_id
            or type(source.version) is not int or source.version != 2
            or source.scope != SCOPE or source.query != QUERY or source.generation != "journal-1"
            or type(source.revision) is not int or source.revision != book.revision
            or source.corrections or not isinstance(source.snapshot, str) or not source.snapshot.strip()
            or not position(source.page_size)):
        raise Hold("CONTEXT_MISMATCH")
    if not hasattr(book, "confirmations"):
        raise Hold("MISSING_HISTORY")
    first = callback_bounds(book)
    if book.inbox != []:
        raise Hold("CONTEXT_MISMATCH")
    if not journal_matches(book, source, first):
        raise Hold("INVALID_JOURNAL")
    if book.outcome[0] == "SEALED_UNACCEPTED" and source.matches:
        raise Hold("MATCH_AFTER_SEAL")
    if len(packet[1]) < len(packet[0]["hashes"]):
        raise Hold("MISSING_PAGE")
    if digest(packet) != digest(source.packet()):
        raise Hold("PACKET_MISMATCH")
    verify_pages(source, packet)
    ticket = book.attempt
    order = book.intents.get(ticket.key)
    if (order != book.trusted[1]["payload"] or ticket.grant != book.grant or book.grant != book.issued
            or ticket.reservation_id != book.trusted[2]["payload"]["reservation_id"]
            or ticket.order_hash != order["intent_hash"]):
        return False
    released = previously_released(book, order)
    consistent_history(book, source, packet[0])
    sealed = book.outcome[0] == "SEALED_UNACCEPTED"
    if sealed:
        if source.status != "ABSENT" or book.orders or book.mapped or source.matches or book.fills:
            return False
    else:
        book.mapped.update(book.orders)
        if not book._linked() or source.status not in TERMINALS | {"OPEN"}:
            return False
    seen, matches = set(), set()
    adjudications, additions = [], []
    for item in source.matches:
        row = item["economics"]
        # A booked X is compared against its original economics, not the conflicting notice.
        x = row["execution_id"]
        key = row["source"], x
        if (not item["match"] or item["match"] in matches
                or item["order"] != "O1" or digest(item["binding"]) != digest(asdict(ticket))
                or row["execution_id"] in seen or row["event_kind"] != "FILL"
                or row["intent_id"] != ticket.ref or row["client_order_ref"] != ticket.ref
                or not valid_economics(row)
                or (key not in book.fills and book.disputes.get(x, row) != row)
                or book.awaiting.get(key, row) != row):
            return False
        if x in book.unresolved or key in book.fills:
            adjudications.append(row)
        else:
            additions.append(row)
        matches.add(item["match"])
        seen.add(row["execution_id"])
    # Trial resolution and independent additions share this transaction copy.
    # No intermediate read is needed, and a missing X cannot authorize a substitute.
    pending = book.unresolved | {x for _, x in book.awaiting}
    if pending - seen and (additions or pending & seen):
        raise Hold("DISPUTE_NOT_RESOLVED")
    for row in adjudications + additions:
        if book._book(row) not in ("BOOKED", "DUPLICATE"):
            return False
    if {x for _, x in book.fills} != seen:
        return False
    leaves = int(order["qty"]) - book.shares
    if source.status == "REJECTED" and seen:
        return False
    if not sealed and (source.status == "FILLED") != (leaves == 0):
        return False
    expected = dict(qty=book.shares, leaves=0 if sealed else leaves,
                    cash=str(book.cash), unsettled="0.00")
    proof = release_proof(book, order, source.status, source.watermark)
    held = Decimal("0.00") if released else proof.amount
    cost, quantity = Decimal("0.00"), 0
    for key, row in book.fills.items():
        qty = int(row["qty_delta"])
        debit = qty * Decimal(row["price"])
        if book.batches.get(key) != (debit, -debit):
            return False
        cost += debit
        quantity += qty
    if source.totals["cash"] != expected["cash"]:
        raise Hold("CASH_MISMATCH")
    if (digest(source.totals) != digest(expected) or book.reserved != held or book.cash + cost != 1000
            or book.allocations != {ticket.reservation_id: proof.original}
            or set(book.batches) != set(book.fills)
            or quantity != book.shares or leaves < 0):
        return False
    # Only a complete and consistent view may resolve a dispute and book a held callback.
    book.absent_disputes.update(pending - seen)
    book.unresolved.difference_update(seen)
    for x in seen:
        book.awaiting.pop((SCOPE[2], x), None)
    if not book.unresolved and not book.awaiting:
        book.order_conflicts.clear()
    if source.status in RELEASING:
        if book.unresolved or book.awaiting:
            raise Hold("TERMINAL_WITH_DISPUTE")
        if not released:
            book.release_proof = proof
            book.releases.add(ticket.reservation_id)
            book.reserved = Decimal("0.00")
            book.audit.append(("RELEASE", ticket.reservation_id, source.watermark))
    book.watermark = source.watermark
    return True


def valid_economics(row):
    """Apply the FILL payload schema to log economics, without persisting transport IDs."""
    template = CHAIN[4]
    payload = template["payload"]
    if "report_id" in row or "source_sequence" in row:
        return False
    projection = dict(row, report_id=payload["report_id"], source_sequence=payload["source_sequence"])
    return EVENT.is_valid(dict(template, payload=projection))


def reconcile(book, source, packet, *, abort=False, diagnostics=None):
    """Atomic H7 + T4. On any failure drop tentative changes, retain the freeze."""
    book.unknown()
    tx = deepcopy(book)
    try:
        if source is None or packet is None:
            raise Hold("MISSING_PROOF")
        if not verified(tx, source, packet):
            raise Hold("ACCOUNT_OR_BINDING_MISMATCH")
    except (KeyError, TypeError, ValueError, IndexError, AttributeError) as error:
        if diagnostics is not None:
            diagnostics.append(str(error) if isinstance(error, Hold) else "MALFORMED_PROOF")
        return "HOLD"
    if abort:
        raise RuntimeError("H5 before commit")
    book.__dict__.update(tx.__dict__)
    return "MATCHED"
