"""S16 H2 business verdict. Only project values after binding their original source."""

from dataclasses import asdict

from backend.core.contracts import cents


STEPS = ("denied", "cleanup", "reread")
PRECHECKS = ("INITIAL", "T1_PENDING", "H2", "BEFORE_CONFIRM")


class Evidence:
    def __init__(self, held, final, reservation_id):
        self.expected = {}
        self.rows = {step: {} for step in STEPS}
        self.failures = []
        self.gaps = []
        self.source_error = None
        self.interrupted = {}
        for step in STEPS:
            oracle = held if step == "denied" else final
            self.expected[step] = dict(
                C=oracle["calls"], S=oracle["submissions"], L=oracle["ledger_business_events"],
                cash_cents=cents(oracle["cash"]), shares=int(oracle["position"]),
                reserved=cents(oracle["reserved"]), releases=oracle["releases"],
                status="CLOSED" if oracle["releases"] else "READY",
                reservation_id=reservation_id, spent=0, consumed=False, verified=True)

    def retain(self, step, field, value):
        """A later read error cannot discard a value already bound to this run."""
        expected = self.expected[step][field]
        label = f"{step}.{field}"
        if type(value) is not type(expected) or (field in ("C", "S", "L") and value < 0):
            self.gaps.append(label)
            return
        if value != expected:
            self.failures.append(label)
        if field in self.rows[step]:
            self.gaps.append(label + ".duplicate")
            return
        self.rows[step][field] = value

    def oms(self, step, tx):
        self.retain(step, "reserved", tx.state.get("reserved"))
        self.retain(step, "releases", len(tx.facts.get("release", {})))
        self.retain(step, "spent", len(tx.facts.get("qa03_spend", {})))
        self.retain(step, "consumed", "consumed_by" in tx.facts)
        self.retain(step, "status", tx.state.get("status"))
        self.retain(step, "reservation_id", (tx.get("reserve") or {}).get("reservation_id"))

    def open_source(self, db, origin, root, fixture):
        """Wrap the original observer, including its constructor's INITIAL call."""
        from backend.simulator.ready import Cut, Registration
        from tests.simulator.qa03_unclaimed import SourceWindow, _directory, _reference

        reference = _reference(origin)
        stages = PRECHECKS + STEPS
        registered = None

        class BoundSource(SourceWindow):
            def observe(window, current, stage):
                nonlocal registered
                history = window.history
                prior = tuple(history)
                if registered is None:
                    registered = window.pin, history, window._parent, window._root
                pin, original_history, parent_id, root_id = registered

                def bound():
                    return (type(pin) is Registration and window.pin is pin and pin.root == root.absolute()
                            and window.history is original_history and window._parent == parent_id
                            and window._root == root_id
                            and current == origin == window._origin and pin.database == reference["database"]
                            and pin.keys == reference["keys"] and pin.intent == reference["raw"])

                try:
                    if not bound() or tuple(s for s, _ in prior) + (stage,) != stages[:len(prior) + 1]:
                        raise RuntimeError("BLOCKED:S16_SOURCE_BINDING")
                    if _directory(pin.root.parent) != parent_id or _directory(pin.root) != root_id:
                        raise RuntimeError("BLOCKED:S16_SOURCE_DIRECTORY")
                    return super().observe(current, stage)
                except Exception as first:
                    self.source_error = first
                    self.gaps.append(f"{stage}.source.{type(first).__name__}")
                    try:
                        # #87 appends once after read_ready checks the registration,
                        # before emitting. Never read either source lane a second time.
                        if len(history) > len(prior) and first.args not in (
                                ("FAIL:S16_UNEXPECTED_SOURCE",), ("BLOCKED:S16_SOURCE_EVIDENCE",)):
                            self.gaps.append(stage + ".source_output")
                        if (not bound() or len(history) != len(prior) + 1
                                or any(history[i] is not row for i, row in enumerate(prior))):
                            raise ValueError("S16_SOURCE_UNATTRIBUTED")
                        name, cut = history[-1]
                        if name != stage or type(cut) is not Cut or any(old is cut for _, old in prior):
                            raise ValueError("S16_SOURCE_NOT_FRESH")
                        self._interrupted(stage, pin.run, cut)
                    except Exception as gap:
                        self.gaps.append(stage + ".source.attribution")
                        first.add_note(f"{stage} source handoff: {gap!r}")
                    raise

        return BoundSource(db, origin, root, fixture)

    def _interrupted(self, stage, run, cut):
        # Preserve independently known positives. An interrupted zero cannot
        # satisfy a mandatory check, even when both lane reads returned zero.
        self.interrupted[stage] = dict(run=run, **asdict(cut))
        for key, value in (("C", cut.calls), ("S", cut.submissions)):
            if type(value) is int and value > 0:
                if stage in STEPS:
                    self.retain(stage, key, value)
                else:
                    self.failures.append(f"{stage}.{key}")
            elif type(value) is not int or value < 0:
                self.gaps.append(f"{stage}.{key}")
        if cut.writer is True:
            self.failures.append(stage + ".writer")

    def source(self, step, source, origin):
        result = source.observe(origin, step)
        for key in ("C", "S"):
            self.retain(step, key, result.get(key))

    def ledger(self, step, window, origin, revision, opening):
        try:
            count = window.observe(origin, step, revision=revision)
        except AssertionError as error:
            # Core retains already-attributed rows even if later scans fail.
            if len(error.args) == 2 and error.args[0] == "S16_UNEXPECTED_LEDGER_ROWS":
                sample = error.args[1]
                if "t4_batch" in sample.counts and sample.counts["t4_batch"] > 0:
                    self.retain(step, "L", sample.counts["t4_batch"])
                self.failures.append(step + ".ledger_rows")
            raise
        self.retain(step, "L", count)
        if type(count) is not int or count != 0:
            self.require()
        # Reconcile the pinned opening with the independently empty batch
        # set. This is a calculation, not a second cash/position source.
        self.retain(step, "cash_cents", opening.cash_cents)
        self.retain(step, "shares", opening.shares)

    def report(self):
        gaps = set(self.gaps)
        deltas = {}
        previous = None
        for step, row in self.rows.items():
            gaps.update(f"{step}.{key}" for key in self.expected[step].keys() - row.keys())
            if previous is not None:
                deltas[step] = {key: value - previous[key] for key, value in row.items()
                                if type(value) is int and key in previous}
            previous = row
        return dict(business="FAIL" if self.failures else "BLOCKED" if gaps else "PASS",
                    violations=self.failures.copy(), missing=sorted(gaps), observed=self.rows, deltas=deltas,
                    interrupted_source=self.interrupted.copy(),
                    optional={"cleanup.transaction": "UNKNOWN", "physical_no_write": "UNKNOWN"}
                    if self.expected["cleanup"]["status"] == "READY" else {},
                    o5=["UNKNOWN", "UNKNOWN"])

    def readback(self, step, source, window, origin, revision, opening):
        # One attempt per observer on this cut. Do not skip a committed batch
        # just because a source file has disappeared, or proceed to another cut.
        try:
            self.source(step, source, origin)
        except Exception as first:
            try:
                self.ledger(step, window, origin, revision, opening)
            except Exception as second:
                first.add_note(f"{step}.ledger: {second!r}")
                self.gaps.append(f"{step}.ledger.{type(second).__name__}")
            raise
        self.ledger(step, window, origin, revision, opening)

    def require(self):
        result = self.report()
        if result["violations"]:
            raise AssertionError("FAIL:S16_H2", result)
        if result["missing"]:
            raise RuntimeError("BLOCKED:S16_H2", result)
