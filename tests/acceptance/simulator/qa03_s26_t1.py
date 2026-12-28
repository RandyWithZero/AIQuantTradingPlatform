"""Evidence from the one local S26 action, retained by the serial parent."""

from contextlib import nullcontext
from dataclasses import asdict, dataclass

from backend.core.contracts import SCOPE, digest
from backend.risk.model import Plan, Verdict
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s22 as health
from tests.acceptance.simulator import qa03_v1 as q
from tests.oms.conftest import connect


@dataclass(frozen=True)
class Unit:
    writer: recovery.Backend
    xid: str | None
    binding: str


def _require(ok, reason):
    if not ok:
        raise RuntimeError("BLOCKED:S26_" + reason)


def _canonical(xid):
    return (type(xid) is str and xid.isascii() and xid.isdecimal() and len(xid) <= 20
            and 0 < int(xid) < 2**64 and str(int(xid)) == xid)


def attempt(window, db, origin, actor, reason, binding, run, retained):
    """Bind the actual refusal to #102's one call. Never run issue a second time."""
    writer = workers._session(db)
    writer.verify(origin.database, db.info.backend_pid)
    identity = digest([binding, run, reason])
    acl = actor.session.operation == "mutate_policy"

    def capture(tx):
        _require(not acl and not retained and tx.db is db and recovery._database(db) == origin.database,
                 "T1_CONNECTION")
        session = workers._session(tx.db)
        session.verify(origin.database, db.info.backend_pid)
        xid = workers._xid(tx.db)
        _require(_canonical(xid) and session == writer and db.execute(
            "SELECT pg_backend_pid(), pg_current_xact_id_if_assigned()::text"
        ).fetchone() == (session.pid, xid), "T1_LOCK")
        retained.append(Unit(session, xid, identity))

    # The ACL branch already runs the original #99 observer inside _policy.
    with (nullcontext() if acl else health._observe(h0=True, case="S26")) as returns:
        result, xid = window.attempt(origin, actor, locked_check=capture)
    assert result == reason
    if acl:
        _require(not retained and xid is None, "UNEXPECTED_T1")
        return result, None
    current = workers._session(db)
    _require(len(retained) == 1 and current == writer, "T1_WRITER")
    _require([name for name, _ in returns] == ["plan_t1", "commit_intent", "issue"]
             and all(value is returns[0][1] for _, value in returns), "T1_RETURN")
    assert returns[0][1] == Plan(Verdict((reason,)))
    return result, Unit(current, xid, digest([binding, run, result]))


def verify(db, origin, actor, reason, binding, run, retained, unit):
    """Validate the handoff before using any low 32-bit row owner."""
    acl = actor.session.operation == "mutate_policy"
    if acl:
        _require(not retained and unit is None, "UNEXPECTED_T1")
    else:
        _require(len(retained) == 1 and type(unit) is Unit and _canonical(unit.xid), "MISSING_XID")
        _require(unit == retained[0] and unit.binding == digest([binding, run, reason]),
                 "T1_MISBOUND")
        unit.writer.verify(origin.database, db.info.backend_pid)

    with connect(origin.schema) as reader, reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        session = workers._session(reader)
        session.verify(origin.database, reader.info.backend_pid)
        _require(session.pid != db.info.backend_pid and recovery._database(reader) == origin.database,
                 "READER")
        if acl:
            _require(q.wire(reader.execute("SELECT xmin::text,* FROM oms_control").fetchall())
                     == q.wire([origin.control])
                     and not reader.execute("SELECT 1 FROM oms_audit").fetchall()
                     and not reader.execute("SELECT 1 FROM data01.quote").fetchall(), "ACL_CHANGED")
            audit = None
        else:
            _require(recovery._status(reader, unit.xid) == "committed", "T1_COMMIT")
            owner = prior._owner(unit.xid)
            state, before = origin.control[3], origin.control[5]
            snapshot = dict(state=state, contents=before, additions=[])
            after = digest([1, "T1", reason, before, snapshot])
            rows = reader.execute("SELECT xmin::text,* FROM oms_audit").fetchall()
            _require(q.wire(rows) == q.wire([(owner, 1, "T1", reason, before, after, snapshot)]),
                     "T1_AUDIT")
            rows = reader.execute("SELECT xmin::text,* FROM oms_control").fetchall()
            _require(q.wire(rows) == q.wire([(owner, *SCOPE, state, 1, after, False)]), "T1_CONTROL")
            _require(reader.execute("SELECT xmin::text FROM data01.quote").fetchall() == [(owner,)]
                     and prior._sample(reader, actor, "S26_CSL_QUOTE")[0] == owner, "T1_QUOTE")
            audit = dict(seq=1, action="T1", reason=reason, fingerprint=after, xmin=owner)
        for table in ("oms_fact", "data01.intake", "data01.event_key", "data01.delivery",
                      "data01.inbox", "data01.outbox"):
            assert not reader.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchall(), table
    return dict(reader=asdict(session), result=reason, audit=audit)
