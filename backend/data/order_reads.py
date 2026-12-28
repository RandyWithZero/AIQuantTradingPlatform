"""Paired access evidence for an isolated SIMULATOR/A lab, never a read grant."""

from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import UUID, uuid4

from psycopg.pq import TransactionStatus

from .outbox import SCOPE, digest, require_scope, require_transaction


def initialize(conn):
    """Once per fresh lab schema after 001, before any business transaction."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("ORDER_READ_OUTER_TRANSACTION")
    with conn.transaction():
        conn.execute("""
            CREATE TABLE qa03_order_read_audit (
                environment text NOT NULL CHECK (environment = 'SIMULATOR'),
                account_id text NOT NULL CHECK (account_id = 'A'),
                viewer_ref uuid NOT NULL,
                viewer_role text NOT NULL CHECK (viewer_role = 'VIEWER'),
                permission text NOT NULL CHECK (permission = 'account:read'),
                target text NOT NULL CHECK (target = 'B'),
                datid oid NOT NULL, pid integer NOT NULL, backend_start timestamptz NOT NULL,
                xid text NOT NULL DEFAULT pg_current_xact_id()::text,
                ordinal integer NOT NULL, action text NOT NULL,
                intent_hash text, result text NOT NULL CHECK (result = 'FORBIDDEN'),
                request_id uuid NOT NULL DEFAULT gen_random_uuid(),
                PRIMARY KEY (environment, account_id, request_id),
                UNIQUE (environment, account_id, xid, ordinal),
                UNIQUE (environment, account_id, xid, viewer_ref, request_id),
                CHECK ((ordinal = 1 AND action = 'pending' AND intent_hash IS NULL)
                    OR (ordinal = 2 AND action = 'replay' AND intent_hash IS NOT NULL))
            );
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON qa03_order_read_audit
                FOR EACH STATEMENT EXECUTE FUNCTION data01.reject_change();
            CREATE TABLE qa03_order_read_parent (
                environment text NOT NULL, account_id text NOT NULL,
                xid text NOT NULL DEFAULT pg_current_xact_id()::text,
                viewer_ref uuid NOT NULL,
                action text NOT NULL CHECK (action = 'read_orders_B'),
                result text NOT NULL CHECK (result = 'FORBIDDEN'),
                pending_id uuid NOT NULL, replay_id uuid NOT NULL,
                request_id uuid NOT NULL DEFAULT gen_random_uuid(),
                PRIMARY KEY (environment, account_id, request_id),
                UNIQUE (environment, account_id, xid),
                CHECK (pending_id <> replay_id AND request_id NOT IN (pending_id, replay_id, viewer_ref)),
                FOREIGN KEY (environment, account_id, xid, viewer_ref, pending_id)
                    REFERENCES qa03_order_read_audit (environment, account_id, xid, viewer_ref, request_id),
                FOREIGN KEY (environment, account_id, xid, viewer_ref, replay_id)
                    REFERENCES qa03_order_read_audit (environment, account_id, xid, viewer_ref, request_id)
            );
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON qa03_order_read_parent
                FOR EACH STATEMENT EXECUTE FUNCTION data01.reject_change()
        """)


def _origin(conn):
    require_transaction(conn)
    row, = conn.execute("""
        SELECT datid, pid, backend_start, pg_current_xact_id()::text
        FROM pg_stat_activity WHERE pid = pg_backend_pid()
    """).fetchall()
    return row


def _check_viewer(viewer):
    # Only the explicit QA path uses the already resolved Core session.
    from backend.core.api import Session
    if (type(viewer) is not Session or viewer.scope != SCOPE or viewer.role != "VIEWER"
            or type(viewer.permissions) is not frozenset or viewer.permissions != {"account:read"}):
        raise RuntimeError("ORDER_READ_VIEWER")


@dataclass(frozen=True, slots=True, eq=False)
class Denials:
    _conn: object = field(repr=False)
    _viewer: object = field(repr=False)
    _intent_hash: str = field(repr=False)
    origin: tuple
    viewer_ref: UUID = field(default_factory=uuid4, init=False)
    # Original RETURNING rows in write order: pending, replay, then their parent.
    _rows: list = field(default_factory=list, init=False, repr=False)

    def _retain(self, row, expected):
        request_id = row[-1]
        if (row[:-1] != expected or type(request_id) is not UUID or not request_id.int
                or request_id in (self.viewer_ref, *self.request_ids)):
            raise RuntimeError("ORDER_READ_AUDIT")
        self._rows.append(row)

    def _check(self, conn, viewer, scope, action, intent):
        _check_viewer(viewer)
        if conn is not self._conn or viewer is not self._viewer or _origin(conn) != self.origin:
            raise RuntimeError("ORDER_READ_BINDING")
        if scope != ("SIMULATOR", "B"):
            raise RuntimeError("ORDER_READ_TARGET")
        ordinal = len(self._rows) + 1
        if (ordinal, action) not in ((1, "pending"), (2, "replay")):
            raise RuntimeError("ORDER_READ_SEQUENCE")
        try:
            require_scope(scope)
        except ValueError as error:
            if error.args != ("FORBIDDEN",):
                raise
            fingerprint = digest(intent) if action == "replay" else None
            if action == "replay" and fingerprint != self._intent_hash:
                raise RuntimeError("ORDER_READ_INTENT")
            actor = (*viewer.scope, self.viewer_ref, viewer.role, "account:read", scope[1])
            call = (ordinal, action, fingerprint, error.args[0])
            row, = conn.execute("""
                INSERT INTO qa03_order_read_audit
                    (environment,account_id,viewer_ref,viewer_role,permission,target,
                     datid,pid,backend_start,ordinal,action,intent_hash,result)
                SELECT %s,%s,%s,%s,%s,%s,datid,pid,backend_start,%s,%s,%s,%s
                FROM pg_stat_activity WHERE pid=pg_backend_pid()
                RETURNING *
            """, (*actor, *call)).fetchall()
            self._retain(row, (*actor, *self.origin, *call))
            if ordinal == 2:
                # Only both actual denials can produce the action receipt.
                parent, = conn.execute("""
                    INSERT INTO qa03_order_read_parent
                        (environment,account_id,viewer_ref,action,result,pending_id,replay_id)
                    VALUES (%s,%s,%s,'read_orders_B','FORBIDDEN',%s,%s)
                    RETURNING *
                """, (*SCOPE, self.viewer_ref, *self.request_ids)).fetchall()
                self._retain(parent, (*SCOPE, self.origin[3], self.viewer_ref, "read_orders_B",
                                      "FORBIDDEN", *self.request_ids))
            raise

    @property
    def request_ids(self):
        return tuple(row[-1] for row in self._rows[:2])

    @property
    def parent_id(self):
        return self._rows[2][-1] if len(self._rows) == 3 else None

    def verify(self, reader):
        """Compare original RETURNING evidence on a different backend after commit."""
        if reader.info.backend_pid == self.origin[1] or self.parent_id is None:
            raise RuntimeError("ORDER_READ_EVIDENCE")
        self._verify_rows(reader, "committed")
        return self.request_ids

    def _verify_rows(self, reader, status):
        xid = self.origin[3]
        rows = reader.execute("""
            SELECT a.*, p.*, a.xmin::text, p.xmin::text, pg_xact_status(a.xid::xid8)
            FROM qa03_order_read_audit a
            JOIN qa03_order_read_parent p USING (environment, account_id, xid, viewer_ref)
            WHERE environment=%s AND account_id=%s AND xid=%s
              AND datid=(SELECT oid FROM pg_database WHERE datname=current_database())
            ORDER BY ordinal
        """, (*SCOPE, xid)).fetchall()
        xmin = str(int(xid) & 0xffffffff)
        pending, replay, parent = self._rows
        if rows != [(*r, *parent, xmin, xmin, status) for r in (pending, replay)]:
            raise RuntimeError("ORDER_READ_EVIDENCE")


@contextmanager
def denials(conn, viewer, original):
    """Own one outer transaction. Catch only the two expected refusals inside."""
    _check_viewer(viewer)
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("ORDER_READ_OUTER_TRANSACTION")
    with conn.transaction():
        pair = Denials(conn, viewer, sha256(original).hexdigest(), _origin(conn))
        yield pair
        if pair.parent_id is None or _origin(conn) != pair.origin:
            raise RuntimeError("ORDER_READ_INCOMPLETE")
        # A rolled-back savepoint can leave RETURNING values in memory.
        pair._verify_rows(conn, "in progress")
