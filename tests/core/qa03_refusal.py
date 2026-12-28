"""S26-only independent L cuts on the original, exclusive QA-03 account."""

from copy import deepcopy
from dataclasses import asdict, replace
from hashlib import sha256

from backend.core import t4
from backend.core.contracts import SCOPE, digest
from backend.risk import gate
from backend.risk.model import Plan, Verdict
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_s26 as local
from tests.acceptance.simulator import qa03_v1 as q
from tests.core.qa03_unclaimed import _BatchReads, _require


class RefusalWindow(_BatchReads):
    """One INITIAL read, one actual attempt, one AFTER_ATTEMPT read. No retry."""

    _event = "S26_LEDGER"

    def __init__(self, db, original, origin, index, ctx, actor):
        fixture, case = prior._fixture("S26")
        _require(type(index) is int and 0 <= index < 7
                 and case["variants"] == [change for change, _ in local.CASES], "S26_CASE")
        variant, self._reason = local.CASES[index]
        # Decode only the parent fixture. No repaired payload, recomputed intent
        # hash or substitute valid I is sent to the business path.
        checked = gate._validate(original.raw, ctx, "T1")
        _require(type(checked) is tuple and gate._risk(ctx, *checked) == Verdict(()), "S26_PARENT")
        order = checked[0]["payload"]
        raw, expected = local._stimulus(original.raw, ctx, variant)
        _require(type(origin.raw) is bytes and origin == replace(original, raw=raw)
                 and (raw == original.raw) == ("role" in variant)
                 and q.wire(origin.control) == q.wire(original.control), "S26_INPUT")
        boundary = actor.session.boundary
        _require(actor == expected and (boundary.environment, boundary.account_id) == SCOPE
                 and actor.portfolio.scope == actor.mandate.scope == origin.control[1:3] == SCOPE
                 and (ctx.session.principal, ctx.session.role, ctx.session.operation)
                 == ("risk1", "RISK", "T1"), "S26_ACTOR")
        self._policy = fixture["policy"]
        self._authority = local._authority(actor, self._policy)
        self._actor = deepcopy(actor)
        self._intent_id = order["intent_id"]
        self._index = index
        self._acl = variant.get("attempt") == "mutate_policy"
        self._writer = db
        self._xid = self._returned = self._audit = None
        self._phase = "INITIAL"
        super().__init__(db, origin)

    def _reference(self, origin):
        return self._intent_id

    def _details(self):
        return dict(variant=self._index + 1, session=asdict(self._actor.session),
                    authority=sha256(self._authority).hexdigest(), t1_xid=self._xid,
                    returned=self._returned, audit=self._audit)

    def observe(self, origin, stage, *, revision):
        phase, self._phase = self._phase, "STOP"
        _require(stage == phase and stage in ("INITIAL", "AFTER_ATTEMPT"), "S26_CUT_ORDER")
        value = super().observe(origin, stage, revision=revision)
        if stage == "INITIAL":
            self._phase = "ATTEMPT"
        return value

    def attempt(self, origin, actor):
        """Replace (never repeat) the #100 local call. Retain its own locked xid8."""
        _require(self._phase == "ATTEMPT", "S26_ATTEMPT_ORDER")
        self._phase = "AFTER_ATTEMPT"
        _require(origin == self._origin and actor == self._actor
                 and type(origin.raw) is bytes and local._authority(actor, self._policy) == self._authority,
                 "S26_ATTEMPT_BINDING")
        db = self._writer
        _require(recovery._database(db) == origin.database, "S26_WRITER")

        def locked(tx):
            _require(tx.db is db and self._xid is None and tx.revision == 0 and not tx.facts
                     and recovery._database(db) == origin.database, "S26_LOCK")
            self._initial(db, origin)
            self._xid = workers._xid(db)

        if self._acl:
            result, xid = local._policy(origin.raw, actor)
            assert result == self._reason and xid is None
        else:
            plan = q.issue(db, origin.raw, actor, origin.keys, locked_check=locked)
            assert plan == Plan(Verdict((self._reason,)))
            _require(self._xid is not None, "S26_MISSING_LOCK")
            result = plan.verdict.primary
        _require(local._authority(actor, self._policy) == self._authority, "S26_AUTHORITY")
        self._returned = result
        return result, self._xid

    @staticmethod
    def _initial(db, origin):
        _require(q.wire(db.execute("SELECT xmin::text,* FROM oms_control").fetchall())
                 == q.wire([origin.control]), "S26_INITIAL_CONTROL")
        for table in ("oms_audit", "oms_fact", "data01.quote"):
            _require(not db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchall(), "S26_INITIAL:" + table)

    def _verify_cut(self, db, origin, revision, stage):
        # Executed AFTER the original table scan, within its same read-only snapshot.
        closing = stage == "AFTER_ATTEMPT"
        expected = int(closing and not self._acl)
        _require(type(revision) is int and revision == expected, "S26_EXPECTED_REVISION")
        _require(not closing or self._returned == self._reason, "S26_NO_REFUSAL")
        tx = t4._account(db, readonly=True)
        state, before = origin.control[3], origin.control[5]
        _require(tx.revision == expected and not tx.facts and q.wire(tx.state) == q.wire(state),
                 "S26_ACCOUNT_CUT")
        for table in ("intake", "event_key", "delivery", "inbox", "outbox"):
            _require(not db.execute(f"SELECT 1 FROM data01.{table} LIMIT 1").fetchall(),
                     "S26_UNEXPECTED_DATA:" + table)
        if not expected:
            _require(self._xid is None, "S26_UNEXPECTED_T1")
            self._initial(db, origin)
            return

        xid = self._xid
        _require(xid != self._setup and recovery._status(db, xid) == "committed", "S26_T1_COMMIT")
        owner = prior._owner(xid)
        snapshot = dict(state=state, contents=before, additions=[])
        after = digest([1, "T1", self._reason, before, snapshot])
        audit = db.execute("SELECT xmin::text,* FROM oms_audit").fetchall()
        _require(q.wire(audit) == q.wire([(owner, 1, "T1", self._reason, before, after, snapshot)]),
                 "S26_REFUSAL_AUDIT")
        self._audit = audit[0]
        control = db.execute("SELECT xmin::text,* FROM oms_control").fetchall()
        _require(q.wire(control) == q.wire([(owner, *SCOPE, state, 1, after, False)]), "S26_CONTROL")
        _require(prior._sample(db, self._actor, "S26_LEDGER_QUOTE")[0] == owner, "S26_QUOTE_OWNER")
