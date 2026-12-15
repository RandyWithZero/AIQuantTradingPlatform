"""Local evidence shared by the callback and H7 transaction boundaries."""
from dataclasses import asdict, dataclass
from decimal import Decimal

from test_vectors import digest


class Hold(ValueError):
    """Internal evidence diagnostic, never a wire error or authorization."""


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
    if (type(book.releases) is not set
            or any(row[0] in ("EXPIRED_BEFORE_CLAIM", "REVOKED_BEFORE_CLAIM") for row in book.audit)):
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


def check_balances(book, order, released):
    """Verify the complete single-order ledger before using it as a trial balance."""
    limit = Decimal(order["limit_price"])
    ordered = int(order["qty"])
    leaves = ordered - book.shares
    cost, quantity = Decimal("0.00"), 0
    for key, row in book.fills.items():
        qty, price = int(row["qty_delta"]), Decimal(row["price"])
        debit = qty * price
        if (key != (row["source"], row["execution_id"]) or qty <= 0 or not 0 < price <= limit
                or book.batches.get(key) != (debit, -debit)):
            raise Hold("INVALID_BATCH")
        cost += debit
        quantity += qty
    if (book.cash + cost != 1000 or quantity != book.shares or leaves < 0
            or set(book.batches) != set(book.fills)
            or book.allocations != {book.attempt.reservation_id: ordered * limit}
            or book.reserved != (0 if released else leaves * limit)):
        raise Hold("INVALID_BALANCES")
