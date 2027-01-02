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
                CHECK ((ordinal = 1 AND action = 'pending' AND intent_hash IS NULL)
                    OR (ordinal = 2 AND action = 'replay' AND intent_hash IS NOT NULL))
            );
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON qa03_order_read_audit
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
    _rows: list = field(default_factory=list, init=False, repr=False)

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
            if row[:-1] != (*actor, *self.origin, *call) or type(row[-1]) is not UUID:
                raise RuntimeError("ORDER_READ_AUDIT")
            self._rows.append(row)
            raise

    @property
    def request_ids(self):
        return tuple(row[-1] for row in self._rows)

    def verify(self, reader):
        """Compare original RETURNING evidence on a different backend after commit."""
        _, pid, _, xid = self.origin
        if reader.info.backend_pid == pid or len(self._rows) != 2:
            raise RuntimeError("ORDER_READ_EVIDENCE")
        rows = reader.execute("""
            SELECT a.*, a.xmin::text, pg_xact_status(a.xid::xid8)
            FROM qa03_order_read_audit a
            WHERE environment=%s AND account_id=%s AND xid=%s
              AND datid=(SELECT oid FROM pg_database WHERE datname=current_database())
            ORDER BY ordinal
        """, (*SCOPE, xid)).fetchall()
        if rows != [(*r, str(int(xid) & 0xffffffff), "committed") for r in self._rows]:
            raise RuntimeError("ORDER_READ_EVIDENCE")
        return self.request_ids


@contextmanager
def denials(conn, viewer, original):
    """Own one outer transaction. Catch only the two expected refusals inside."""
    _check_viewer(viewer)
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise RuntimeError("ORDER_READ_OUTER_TRANSACTION")
    with conn.transaction():
        pair = Denials(conn, viewer, sha256(original).hexdigest(), _origin(conn))
        yield pair
        if len(set(pair.request_ids)) != 2 or _origin(conn) != pair.origin:
            raise RuntimeError("ORDER_READ_INCOMPLETE")
