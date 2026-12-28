"""One synthetic account in a dedicated PostgreSQL schema, READ COMMITTED."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from uuid import UUID

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from backend.data.outbox import SCOPE, digest


DDL = """
CREATE TABLE oms_control (
    environment text PRIMARY KEY CHECK (environment='SIMULATOR'),
    account_id text NOT NULL CHECK (account_id='A'),
    state jsonb NOT NULL,
    revision bigint NOT NULL,
    fingerprint text NOT NULL,
    damaged boolean NOT NULL DEFAULT false
);
CREATE TABLE oms_fact (
    kind text NOT NULL,
    identity text NOT NULL,
    body jsonb NOT NULL,
    PRIMARY KEY(kind, identity)
);
CREATE TABLE oms_audit (
    seq bigint PRIMARY KEY,
    action text NOT NULL,
    result text NOT NULL,
    before_hash text NOT NULL,
    after_hash text NOT NULL,
    snapshot jsonb NOT NULL
);
"""


def _idle(db):
    # Returning from a savepoint would acknowledge uncommitted work.
    if db.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("OUTER_TRANSACTION")


def initialize(db, *, source=None):
    """Create once in an empty isolated lab schema. Never reinitialize on recovery."""
    _idle(db)
    state = dict(status="EMPTY", frozen=False, since=None, lease=None, reserved=0,
                 last_time=None, watermark=0, deliveries=0)
    if source is not None:
        state = dict(source=source, orders={"US-S": state.copy(), "HK-S": state.copy()})
    with db.transaction():
        db.execute(DDL)
        db.execute("INSERT INTO oms_control VALUES (%s,%s,%s,0,%s,false)",
                   (*SCOPE, Jsonb(state), digest([state, {}])))


@dataclass
class Locked:
    db: object
    state: dict
    facts: dict
    revision: int
    result: str = "OK"
    pending: list = field(default_factory=list)
    attempt_submit_id: UUID | None = field(default=None, init=False)

    def get(self, kind, key="one"):
        return self.facts.get(kind, {}).get(key)

    def add(self, kind, value, key="one"):
        rows = self.facts.setdefault(kind, {})
        if key in rows:
            raise RuntimeError("DUPLICATE_FACT")
        rows[key] = value
        self.pending.append((kind, key, Jsonb(value)))

    def outcome(self, code):
        self.result = code
        return code

    def require_new_intent(self):
        """Single-order v1 admission under the account lock, after both key misses."""
        if self.state["frozen"] is not False:
            raise ValueError("ACCOUNT_FROZEN")
        # CALL may roll back after the venue accepted. T2 survives even if
        # RECOVER never starts. Do not wait for an UNKNOWN audit to block risk.
        if self.state["status"] == "ATTEMPTED" or (
                "mapping" not in self.facts and ("attempt" in self.facts or "consumed_by" in self.facts)):
            raise ValueError("ACCOUNT_BUSY")

    def hold(self, code, now):
        s = self.state
        s["frozen"] = True
        if self.get("attempt") and not self.get("mapping"):
            now = self.get("attempt")["value"]["claimed_at"]
        if s["since"] is None or (now is not None and now < s["since"]):
            s["since"] = now
        if s["status"] != "NEEDS_REVIEW":
            s["status"] = "UNKNOWN" if self.get("attempt") else "HOLD"
        return self.outcome(code)


def _read(db):
    facts = {}
    for kind, key, value in db.execute("SELECT kind, identity, body FROM oms_fact"):
        facts.setdefault(kind, {})[key] = value
    return facts


def _intact(db, revision, anchor, state, facts):
    previous = None
    count = 0
    for seq, action, result, before, after, snapshot in db.execute(
            "SELECT * FROM oms_audit ORDER BY seq"):
        count += 1
        if (seq != count or (previous is not None and previous != before)
                or digest([seq, action, result, before, snapshot]) != after):
            return False
        previous = after
    if count != revision or (count and previous != anchor):
        return False
    if count:
        return digest([state, facts]) == snapshot["contents"]
    return digest([state, facts]) == anchor and not facts


@contextmanager
def locked(db, action):
    _idle(db)
    submit_id = None
    with db.transaction():
        db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
        row = db.execute("""
            SELECT state, revision, fingerprint, damaged FROM oms_control
            WHERE environment=%s AND account_id=%s FOR UPDATE
        """, SCOPE).fetchone()
        if not row:
            raise RuntimeError("ACCOUNT_UNAVAILABLE")
        state, revision, anchor, damaged = row
        facts = _read(db)
        if damaged or not _intact(db, revision, anchor, state, facts):
            # Do not turn a broken history into the new trusted baseline.
            db.execute("UPDATE oms_control SET damaged=true, state=jsonb_set(state, '{frozen}', 'true')")
            yield None
            return
        tx = Locked(db, state, facts, revision)
        yield tx
        for values in tx.pending:
            db.execute("INSERT INTO oms_fact VALUES (%s,%s,%s)", values)
        if digest(_read(db)) != digest(facts):
            raise RuntimeError("FACT_WRITE_MISMATCH")
        snapshot = dict(state=state, contents=digest([state, facts]),
                        additions=[(k, i) for k, i, _ in tx.pending])
        # A scope refusal has no issuance or reservation to identify the action.
        # Bind the original UUID to this locked audit and its fingerprint.
        if action == "T1" and tx.result in (
                "ACCOUNT_MISMATCH", "AUTH_SCOPE_MISMATCH", "ENVIRONMENT_MISMATCH"):
            submit_id, = db.execute("SELECT gen_random_uuid()").fetchone()
            if type(submit_id) is not UUID or not submit_id.int:
                raise RuntimeError("INVALID_SUBMIT_AUDIT_UUID")
            snapshot["attempt_submit"] = str(submit_id)
        seq = revision + 1
        fingerprint = digest([seq, action, tx.result, anchor, snapshot])
        insert = "INSERT INTO oms_audit VALUES (%s,%s,%s,%s,%s,%s)"
        values = (seq, action, tx.result, anchor, fingerprint, Jsonb(snapshot))
        if submit_id is None:
            db.execute(insert, values)
        else:
            rows = db.execute(insert + " RETURNING snapshot->>'attempt_submit'", values).fetchall()
            if rows != [(str(submit_id),)]:
                raise RuntimeError("SUBMIT_AUDIT_WRITE_MISMATCH")
        db.execute("UPDATE oms_control SET state=%s, revision=%s, fingerprint=%s",
                   (Jsonb(state), seq, fingerprint))
    # Publish only after the outer transaction returns successfully.
    tx.attempt_submit_id = submit_id


def committed(db):
    """Called under the account row lock. Never include pending in-memory facts."""
    state, revision, anchor, damaged = db.execute("""
        SELECT state, revision, fingerprint, damaged FROM oms_control
        WHERE environment=%s AND account_id=%s FOR SHARE
    """, SCOPE).fetchone()
    facts = _read(db)
    if damaged or not _intact(db, revision, anchor, state, facts):
        raise ValueError("HISTORY_DAMAGED")
    return Locked(db, state, facts, revision)


def order_view(account, route):
    """Per-order projection of a single locked aggregate and audit revision."""
    prefix = route + ":"
    facts = {kind[len(prefix):]: entries.copy() for kind, entries in account.facts.items()
             if kind.startswith(prefix)}
    # This lab has exactly one (SIMULATOR, A, LOCAL_SIM) namespace.
    # Route selects a projection, never a component of the execution key.
    fills = {x: fill for x, fill in account.facts.get("fill", {}).items()
             if fill["ticket"]["route"] == route}
    if fills:
        facts["fill"] = fills
    return Locked(account.db, account.state["orders"][route], facts, account.revision)


def merge_order(account, route, tx):
    for kind, key, _ in tx.pending:
        account.add(kind if kind == "fill" else route + ":" + kind, tx.get(kind, key), key)
    account.outcome(tx.result)
