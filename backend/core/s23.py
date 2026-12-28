"""One synthetic option holding in the existing S23 account. No settlement path."""

from dataclasses import dataclass

from psycopg.types.json import Jsonb

from backend.data.outbox import require_transaction

from .contracts import SCOPE, digest


def contract():
    """ADR 0002 identity of O. Neither preview size nor premium is a holding."""
    return dict(security_type="OPTION", instrument_id="SYNTH-CALL", underlying="SYNTH",
                right="CALL", strike="10.00", expiry="2026-02-20", currency="USD",
                multiplier="100", qty_unit="CONTRACT",
                deliverable=dict(instrument_id="SYNTH", qty="100", qty_unit="SHARE"))


def _require(ok, code):
    if not ok:
        raise RuntimeError("BLOCKED:S23_" + code)


def _origin(db):
    # Reject a shadowed, replaced, temporary, inherited or filtered relation.
    rows = db.execute("""
        SELECT current_database(), current_schema(), c.relname, c.oid, c.relfilenode
          FROM pg_catalog.pg_class c
         WHERE c.oid IN (to_regclass('oms_control'), to_regclass('t4_batch'),
                         to_regclass('t4_option_position'))
           AND c.relnamespace=current_schema()::regnamespace AND c.relkind='r'
           AND c.relpersistence='p' AND NOT c.relrowsecurity AND NOT c.relhassubclass
         ORDER BY c.relname
    """).fetchall()
    _require([r[2] for r in rows] == ["oms_control", "t4_batch", "t4_option_position"],
             "POSITION_SOURCE")
    return tuple(rows)


@dataclass(frozen=True)
class OptionPosition:
    """Keep the account and relation identities outside the data under review."""

    origin: tuple
    opening: tuple
    writer_pid: int

    @classmethod
    def open(cls, db, portfolio, *, contracts):
        """One explicit opening in the same transaction as the original T4 tables."""
        require_transaction(db)
        _require(type(contracts) is int and portfolio.scope == SCOPE and portfolio.complete is True
                 and portfolio.currency == "USD" and portfolio.snapshot_id and portfolio.as_of,
                 "POSITION_OPENING")
        _require(db.execute("""
            SELECT environment,account_id,revision,state->>'status',damaged
              FROM oms_control FOR UPDATE
        """).fetchall() == [(*SCOPE, 0, "EMPTY", False)], "POSITION_ACCOUNT")
        xid = int(db.execute("SELECT pg_current_xact_id()::text").fetchone()[0])
        _require(db.execute("""
            SELECT xmin::text FROM pg_catalog.pg_class
             WHERE oid='t4_batch'::regclass AND relnamespace=current_schema()::regnamespace
        """).fetchall() == [(str(xid & 0xffffffff),)], "POSITION_ENROLLMENT")
        db.execute("""
            CREATE TABLE t4_option_position (
                environment text PRIMARY KEY REFERENCES oms_control(environment),
                account_id text NOT NULL CHECK (account_id='A'),
                snapshot_id text NOT NULL, as_of text NOT NULL,
                opening_xid xid8 NOT NULL, instrument jsonb NOT NULL, contracts bigint NOT NULL
            )
        """)
        opening = (*SCOPE, portfolio.snapshot_id, portfolio.as_of, str(xid))
        saved = db.execute("""
            INSERT INTO t4_option_position
            VALUES (%s,%s,%s,%s,pg_current_xact_id(),%s,%s)
            RETURNING opening_xid::text, contracts
        """, (*opening[:4], Jsonb(contract()), contracts)).fetchall()
        _require(saved == [(str(xid), contracts)], "POSITION_ENROLLMENT")
        return cls(_origin(db), opening, db.info.backend_pid)

    def read(self, reader, tx, ordinal):
        """Read current signed contracts from the same stock cut. Never seed on read."""
        require_transaction(reader)
        _require(reader.info.backend_pid != self.writer_pid and tx.db is reader
                 and type(ordinal) is int and 0 <= ordinal <= 3 and tx.revision == ordinal
                 and reader.execute("""
                     SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only')
                 """).fetchone() == ("repeatable read", "on"), "POSITION_READER")
        _require(_origin(reader) == self.origin, "POSITION_ORIGIN")
        _require(reader.execute("SELECT environment,account_id,revision,damaged FROM oms_control")
                 .fetchall() == [(*SCOPE, ordinal, False)], "POSITION_ACCOUNT")
        # Single-contract experiment. Inspect the full set so a missing or
        # misbound row cannot be filtered away or folded into an aggregate.
        rows = reader.execute("""
            SELECT environment,account_id,snapshot_id,as_of,opening_xid::text,instrument,contracts
              FROM t4_option_position
        """).fetchall()
        _require(len(rows) == 1, "POSITION_MISSING")
        row, = rows
        _require(row[:5] == self.opening and digest(row[5]) == digest(contract())
                 and type(row[6]) is int, "POSITION_BINDING")
        return row[6]
