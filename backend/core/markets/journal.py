"""Caller-owned PostgreSQL transactions on a dedicated disposable simulator schema."""

from dataclasses import dataclass
from hashlib import sha256

from psycopg.types.json import Jsonb

from backend.data.outbox import digest, require_scope, require_transaction

from .samples import decode, identifier
from .stocks import Book


@dataclass(frozen=True)
class Access:
    scope: tuple[str, str]
    permitted: bool
    live_enabled: bool
    allow_options: bool
    verified_snapshot: bool = False
    # Canonical event digests from the adapter's independent static plan.
    offline_digests: frozenset[str] = frozenset()


def _authorize(db, access):
    if (type(access) is not Access or access.permitted is not True
            or access.live_enabled is not False or access.allow_options is not False):
        raise ValueError("FORBIDDEN")
    require_scope(access.scope)
    require_transaction(db)


def _lock(db):
    row = db.execute("""SELECT received, applied, chain, seal, hold FROM core_account
                        WHERE environment='SIMULATOR' AND account_id='A' FOR UPDATE""").fetchone()
    if row is None:
        raise RuntimeError("MISSING_ACCOUNT")
    return row


def _link(previous, number, callback, route, source, proof, raw):
    return digest([previous, number, callback, route, source,
                   None if proof is None else sha256(proof).hexdigest(), sha256(raw).hexdigest()])


def _confirmed_offline(access, source, acceptance, raw):
    # source is transport metadata supplied by the trusted caller, never a JSON field.
    if source != "OFFLINE_SAMPLE" or acceptance is not None or not access.offline_digests:
        return False
    try:
        return digest(decode(raw)) in access.offline_digests
    except (ValueError, RecursionError):
        return False


def receive(db, access, *, callback, route, source, acceptance, raw) -> int | str:
    """Return a stock inbox number or OFFLINE_REJECTED. Commit before acknowledging."""
    _authorize(db, access)
    if source == "VERIFIED_SNAPSHOT" and access.verified_snapshot is not True:
        raise ValueError("FORBIDDEN")
    if (type(raw) is not bytes or (acceptance is not None and type(acceptance) is not bytes)
            or not all(identifier(k) for k in (callback, route, source))):
        raise ValueError("INVALID_DELIVERY")
    if _confirmed_offline(access, source, acceptance, raw):
        # Keep the rejection durable without acquiring or advancing any stock state.
        db.execute("""INSERT INTO offline_rejection
                      (environment, account_id, callback, route, source, raw, reason)
                      VALUES (%s,%s,%s,%s,%s,%s,'OFFLINE_REJECTED')""",
                   (*access.scope, callback, route, source, raw))
        return "OFFLINE_REJECTED"
    received, _, chain, _, _ = _lock(db)
    row = (received + 1, callback, route, source, acceptance, raw)
    link = _link(chain, *row)
    db.execute("INSERT INTO core_delivery VALUES (%s,%s,%s,%s,%s,%s)", row)
    db.execute("UPDATE core_account SET received=%s, chain=%s", (received + 1, link))
    return received + 1


def _receipt(book, row, link):
    number, callback, route, source, proof, raw = row
    return dict(number=number, callback=callback, chain=link,
                **book.apply(route, source, proof, raw))


def _restore(db, received, applied, chain, seal):
    rows = db.execute("""SELECT number, callback, route, source, acceptance, raw
                         FROM core_delivery ORDER BY number""").fetchall()
    receipts = db.execute("SELECT number, audit FROM core_receipt ORDER BY number").fetchall()
    if len(rows) != received or len(receipts) != applied or applied > received:
        return None
    book = Book()
    link = ""
    prefix = ""
    head = None
    for number, row in enumerate(rows, 1):
        if row[0] != number:
            return None
        link = _link(link, *row)
        if number <= applied:
            position, audit = receipts[number - 1]
            if book.frozen or position != number or digest(_receipt(book, row, link)) != digest(audit):
                return None
            prefix = digest([prefix, audit])
        elif number == applied + 1:
            head = row, link
    if chain != link or seal != prefix:
        return None
    return book, head


def recover(db, access):
    """T4. Verify the whole prefix, then settle at most one FIFO delivery. ACK after commit."""
    _authorize(db, access)
    received, applied, chain, seal, hold = _lock(db)
    restored = _restore(db, received, applied, chain, seal)
    if restored is None or hold != restored[0].frozen:
        db.execute("UPDATE core_account SET hold='HISTORY_INVALID'")
        return dict(code="HISTORY_INVALID", balances=None)
    book, head = restored
    code = "IDLE"
    if hold:
        code = "FROZEN"
    elif head:
        audit = _receipt(book, *head)
        applied += 1
        code = audit["code"]
        db.execute("INSERT INTO core_receipt VALUES (%s,%s)", (applied, Jsonb(audit)))
        db.execute("UPDATE core_account SET applied=%s, seal=%s, hold=%s",
                   (applied, digest([seal, audit]), book.frozen))
    return dict(code=code, balances=book.balances(), frozen=book.frozen,
                applied=applied, pending=received - applied)
