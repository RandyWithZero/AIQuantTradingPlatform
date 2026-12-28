"""S22 only. Keep the actual local stimulus beside the original I registration."""

from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256

from backend.core import t4
from backend.core.contracts import SCOPE
from backend.simulator import ready
from backend.simulator.evidence import Config
from tests.acceptance.simulator import qa03_s05 as recovery
from tests.acceptance.simulator import qa03_s06 as workers
from tests.acceptance.simulator import qa03_s15 as prior
from tests.acceptance.simulator import qa03_v1 as q
from tests.acceptance.simulator.qa03_s26_csl import Cut
from tests.core.qa03_refusal import RefusalWindow, _read_audit
from tests.core.qa03_unclaimed import BatchWindow
from tests.simulator.qa03_unclaimed import _directory, _reference


class Window(BatchWindow):
    """Use the shared physical scan. A refused S22 T1 has no issued order."""

    _event = "S22_LEDGER"

    def __init__(self, db, root, fixture, origin, variant, ctx, reason):
        assert ctx.portfolio.scope == ctx.mandate.scope == origin.control[1:3] == SCOPE
        assert (ctx.session.boundary.environment, ctx.session.boundary.account_id) == SCOPE
        self.db, self.origin, self.root, self.ctx = db, origin, root, ctx
        self.reason, self.h0 = reason, variant["at"] == "H0"
        self.opening = self.xid = self.plan = self.t1 = self.received = None
        self.observed = []
        self.config = Config(**fixture["configuration"], instrument_id="SYNTH",
                             venue="LOCAL_SIM", currency="USD", tick_cents=1)
        parent = _directory(root.parent)
        self.pin = ready.enroll(root, self.config, q.SESSIONS.get, "venue", **_reference(origin))
        self.directories = parent, _directory(root)
        self.binding = dict(run=self.pin.run, database=origin.database, keys=asdict(origin.keys),
                            intent=sha256(origin.raw).hexdigest(), variant=variant.copy(), reason=reason,
                            session=asdict(ctx.session), quote=asdict(ctx.quote), entitled=ctx.entitled,
                            portfolio_at=ctx.portfolio.as_of, initial_connected=ctx.connected)
        self._cut("INITIAL", 0)

    def _details(self):
        return dict(binding=self.binding, writer=asdict(self._writer_session), locked_xid=self.xid,
                    issued_t1=self.t1, received=self.received)

    def capture(self, tx):
        assert self.xid is None and tx.db is self.db and recovery._database(tx.db) == self.origin.database
        assert workers._session(tx.db) == self._writer_session
        expected = ["INITIAL"] if self.h0 else ["INITIAL", "T1_PENDING", "H2_READY"]
        assert self.observed == expected
        if self.h0:
            RefusalWindow._initial(tx.db, self.origin)
            self._no_intake(tx.db)
            self.check_local(tx, self.origin)
        self.xid = workers._xid(tx.db)
        assert self.xid not in (self._setup, self.t1, self.received)

    @staticmethod
    def _no_intake(db):
        for table in ("intake", "event_key", "delivery", "inbox", "outbox"):
            assert not db.execute(f"SELECT 1 FROM data01.{table} LIMIT 1").fetchall(), table

    def pending(self, plan, xid):
        assert not self.h0 and self.t1 is None and self.xid is None
        self.plan, self.t1 = plan, xid
        self._cut("T1_PENDING", 1)

    def ready(self, pair):
        plan, t1, received = pair
        assert plan is self.plan and t1 == self.t1 and self.received is None
        self.received = received
        self._cut("H2_READY", 2)

    def _verify_cut(self, db, origin, revision, stage):
        if stage != "H0_REFUSED":
            super()._verify_cut(db, origin, revision, stage)
        if stage == "local":
            return
        tx = t4._account(db, readonly=True)
        if stage in ("INITIAL", "H0_REFUSED"):
            assert tx.revision == revision and not tx.facts and tx.state == origin.control[3]
            self._no_intake(db)
            if stage == "INITIAL":
                RefusalWindow._initial(db, origin)
                return
            assert self.h0 and revision == 1 and self.xid is not None
            audit = _read_audit(db, origin, self.xid, self.reason)
            assert db.execute("SELECT xmin::text FROM data01.quote").fetchall() == [(audit[0],)]
            assert prior._sample(db, self.ctx, "S22_LEDGER_QUOTE")[0] == audit[0]
            return

        assert not self.h0 and recovery._status(db, self.t1) == "committed"
        assert tx.get("originals") == q.originals(self.ctx, origin.raw, self.plan)
        assert tx.get("binding") == self.plan.binding_hash
        assert q.wire(tx.get("reserve")) == q.wire(asdict(self.plan.reservation))
        assert db.execute("SELECT xmin::text FROM oms_fact WHERE kind='reserve'").fetchall() == [
            (prior._owner(self.t1),)]
        assert self.plan.reservation.reserved_cents == 10000
        status = "PENDING" if stage == "T1_PENDING" else "READY"
        expected = dict(origin.control[3], status=status, lease=asdict(q.LEASE), reserved=10000)
        assert q.wire(tx.state) == q.wire(expected)
        assert all(list(values) == ["one"] for values in tx.facts.values())
        facts = {"originals", "binding", "reserve"}
        if stage == "T1_PENDING":
            assert revision == 1 and set(tx.facts) == facts
            assert prior._anchor(db)[:2] == (prior._owner(self.t1), 1)
            return
        assert stage in ("H2_READY", "H2_DENIED") and revision == 2
        assert set(tx.facts) == facts | {"work"}
        assert recovery._status(db, self.received) == "committed"
        assert prior._anchor(db)[:2] == (prior._owner(self.received), 2)
        q.verify_work(tx, self.ctx, origin.raw, self.plan)
        if stage == "H2_DENIED":
            assert recovery._status(db, self.xid) == "aborted"

    @contextmanager
    def after(self, stage, revision):
        try:
            yield
        except Exception as first:
            self._cut(stage, revision, first)
            raise
        self._cut(stage, revision)

    def _cut(self, stage, revision, first=None):
        cut = Cut(stage, self.binding)
        errors = [] if first is None else [("attempt", first)]
        if isinstance(first, AssertionError):
            cut.failures.append("attempt")
        try:
            assert self.pin.root == self.root.absolute() and self.pin.run == self.binding["run"]
            current = ready.read_ready(self.pin, self.config, q.SESSIONS.get, "oms", **_reference(self.origin))
            cut._publish_source(current, self.root, self.directories, self.opening)
        except Exception as error:
            errors.append(("source", error))

        # Set up only once, after both initial frames. Always scan an existing
        # window on a later gap, including a missed return from the business call.
        try:
            if stage == "INITIAL":
                if not (errors or cut.gaps or cut.failures or None in (cut.counts["C"], cut.counts["S"])):
                    super().__init__(self.db, self.origin)
                    cut.read_batches(self, self.origin, revision)
            else:
                cut.verified = stage if first is None else None
                cut.read_batches(self, self.origin, revision)
        except Exception as error:
            errors.append(("ledger", error))

        cut.gaps.extend(k for k, value in cut.counts.items() if value is None)
        cut.gaps.extend(f"{lane}: {err!r}" for lane, err in errors)
        try:
            q.emit("S22_CSL", stage=stage, binding=self.binding, counts=cut.counts,
                   source=asdict(cut.source) if cut.source is not None else None,
                   locked_xid=self.xid, violations=cut.failures, missing=cut.gaps,
                   health_source="UNKNOWN" if not self.h0 else "N/A", o5=["UNKNOWN", "UNKNOWN"])
        except Exception as error:
            errors.append(("output", error))
            cut.gaps.append("output")
        cause = errors[0][1] if errors else None
        if cut.failures:
            raise AssertionError("FAIL:S22_CSL", cut.failures, cut.gaps) from cause
        if cut.gaps:
            raise RuntimeError("BLOCKED:S22_CSL", cut.gaps) from cause
        if stage == "INITIAL":
            self.opening = cut
        self.observed.append(stage)
