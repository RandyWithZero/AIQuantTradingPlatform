"""S16 H2 only. One original QA-03 schema, no T2 ticket or synthetic T4 cursor."""

import json
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from hashlib import sha256
from re import fullmatch

from backend.core import t4
from backend.core.contracts import decode
from backend.data import outbox
from backend.oms import store
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_v1 as q
from tests.oms.conftest import connect


# Read the original business table first. No join, ref filter, OMS counter or
# implicit zero for an absent table. Detect even rows under an unexpected key.
TABLES = ("t4_batch", "t4_inbox", "t4_receipt", "t4_ack_slot", "t4_control")


def _require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def _relation(db, table):
    # Table names come exclusively from TABLES. Pin the relation during the scan.
    db.execute(f"LOCK TABLE {table} IN ACCESS SHARE MODE")
    rows = db.execute("""
        SELECT oid, relfilenode FROM pg_catalog.pg_class
        WHERE oid = pg_catalog.to_regclass(%s) AND relnamespace = current_schema()::regnamespace
          AND relkind = 'r' AND relpersistence = 'p' AND NOT relrowsecurity
    """, (table,)).fetchall()
    _require(len(rows) == 1, "S16_RELATION:" + table)
    return rows[0]


@dataclass
class _Sample:
    stage: str
    counts: dict = field(default_factory=dict)
    batches: tuple = ()
    reader: recovery.Backend | None = None
    gap: str | None = None

    def result(self):
        if any(type(n) is int and n > 0 for n in self.counts.values()):
            return "FAIL"
        if (self.gap is not None or set(self.counts) != set(TABLES)
                or any(type(n) is not int or n != 0 for n in self.counts.values())):
            return "BLOCKED"
        return "EMPTY"


def _verify_order(db, origin, revision):
    """Bind the read to the original I and T1 keys, independently of L."""
    tx = t4._account(db, readonly=True)
    _require(type(revision) is int and revision in (0, 1, 2, 3)
             and tx.revision == revision, "S16_LEDGER_REVISION")
    if tx.revision == 0:
        _require(not tx.facts and tx.state == origin.control[3], "S16_INITIAL")
        return
    original = tx.get("originals")
    keys = origin.keys
    decision = json.loads(original["decision"])
    risk = decision["payload"]
    ref = json.loads(origin.raw)["payload"]["intent_id"]
    _require(original["intent"].encode() == origin.raw and decision["event_id"] == keys.event_id
             and risk["decision_id"] == keys.decision_id and risk["intent_id"] == ref
             and risk["authorization_id"] == keys.authorization_id
             and risk["reservation_id"] == tx.get("reserve")["reservation_id"] == keys.reservation_id,
             "S16_ORIGINAL_KEYS")
    if tx.revision >= 2:
        _require(tx.get("work") == [ref, ref, keys.authorization_id, keys.reservation_id], "S16_WORK")


class _BatchReads:
    """Shared physical reads. Each scenario must bind its own input and OMS cut."""

    def __init__(self, db, origin):
        store._idle(db)
        self._origin = deepcopy(origin)
        self._sessions = set()
        _require(fullmatch(r"qa03_[0-9a-f]{32}", origin.schema)
                 and origin.schema == origin.database[3], "S16_SCHEMA")
        self._ref = self._reference(origin)
        with db.transaction():
            _require(recovery._database(db) == origin.database, "S16_DATABASE")
            session = workers._session(db)
            session.verify(origin.database, db.info.backend_pid)
            self._writer_session = session
            self._sessions.add(session)
            tx = store.committed(db)
            _require(tx.revision == 0 and tx.state["status"] == "EMPTY" and not tx.facts
                     and db.execute("SELECT xmin::text,* FROM oms_control").fetchall() == [origin.control]
                     and not db.execute("SELECT 1 FROM data01.quote").fetchall(), "S16_LATE_SETUP")
            # Same tables as T4.initialize, but no source match, control row or
            # posting. CREATE without IF NOT EXISTS fails closed on reuse.
            db.execute(t4._DDL)
            self._relations = tuple(_relation(db, name) for name in TABLES)
            self._setup = workers._xid(db)

    def _scan(self, db, origin, revision, sample):
        outbox.require_transaction(db)
        _require(origin == self._origin and recovery._database(db) == self._origin.database,
                 "S16_LEDGER_ORIGIN")
        _require(recovery._status(db, self._setup) == "committed", "S16_LEDGER_SETUP")
        for name, identity in zip(TABLES, self._relations, strict=True):
            _require(_relation(db, name) == identity, "S16_REPLACED:" + name)
            if name == "t4_batch":
                rows = db.execute("SELECT xmin::text,* FROM t4_batch ORDER BY n").fetchall()
                sample.counts[name] = len(rows)
                sample.batches = tuple((xmin, asdict(t4.Posting(*row))) for xmin, *row in rows)
            else:
                (count,), = db.execute(f"SELECT count(*) FROM {name}").fetchall()
                sample.counts[name] = count
        self._verify_cut(db, origin, revision, sample.stage)

    def _finish(self, sample, error):
        result = sample.result()
        try:
            q.emit(self._event, **self._details(), **asdict(sample), ref=self._ref, keys=asdict(self._origin.keys),
                   intent_sha256=sha256(self._origin.raw).hexdigest(), database=self._origin.database,
                   setup_xid=self._setup, relations=dict(zip(TABLES, self._relations)), result=result)
        except Exception as report_error:
            if result == "FAIL":
                raise AssertionError("S16_UNEXPECTED_LEDGER_ROWS", sample) from report_error
            raise RuntimeError(f"BLOCKED:{self._event}_REPORT", sample) from report_error
        if result == "FAIL":
            raise AssertionError("S16_UNEXPECTED_LEDGER_ROWS", sample) from error
        if result != "EMPTY":
            raise RuntimeError(f"BLOCKED:{self._event}_EVIDENCE", sample) from error
        return sample.counts["t4_batch"]

    def observe(self, origin, stage, *, revision):
        """Read a new committed cut. Keep observed violations on later loss."""
        sample = _Sample(stage)
        phase = "connect"
        try:
            with connect(self._origin.schema) as reader:
                phase = "transaction"
                with reader.transaction():
                    reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
                    session = workers._session(reader)
                    session.verify(self._origin.database, reader.info.backend_pid)
                    _require(session not in self._sessions, "S16_REUSED_READER")
                    self._sessions.add(session)
                    sample.reader = session
                    phase = "scan"
                    self._scan(reader, origin, revision, sample)
                    phase = "transaction_exit"
                _require(phase == "transaction_exit", "S16_INCOMPLETE_READ")
                phase = "connection_exit"
            _require(phase == "connection_exit", "S16_INCOMPLETE_EXIT")
        except Exception as error:
            sample.gap = f"{phase}:{type(error).__name__}"
            return self._finish(sample, error)
        return self._finish(sample, None)


class BatchWindow(_BatchReads):
    """S16 requires a valid original order and its issued decision after T1."""

    _event = "S16_LEDGER"

    def _reference(self, origin):
        return outbox.canonical_intent(decode(origin.raw, "OrderIntent"))["intent_id"]

    def _details(self):
        return {}

    def _verify_cut(self, db, origin, revision, stage):
        _verify_order(db, origin, revision)

    def check_local(self, tx, origin):
        """Same-transaction guard for #75 snapshots. Never the independent L."""
        sample = _Sample("local")
        try:
            self._scan(tx.db, origin, tx.revision, sample)
        except Exception as error:
            sample.gap = f"local:{type(error).__name__}"
            self._finish(sample, error)
        else:
            self._finish(sample, None)
