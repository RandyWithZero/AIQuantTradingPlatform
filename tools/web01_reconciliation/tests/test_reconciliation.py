from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from io import StringIO
import unittest
from unittest.mock import patch

from tools.web01_reconciliation.fixtures import (
    A, A1, A2, B, B1, B2, B3, B4, C, R, baseline, last_fields, vectors,
)
from tools.web01_reconciliation.source import Birth, Counts, Field
from tools.web01_reconciliation.validator import Journal, Pair, reconcile


EXPECTED = {
    "D00": ("10", 0, set()),
    "D01": ("01", 2, {"shared_or_late_source"}),
    "D02": ("03", 2, {"missing_stream", "missing_key", "source_closure"}),
    "D03": ("03", 2, {"missing_stream", "source_closure"}),
    "D04": ("03", 2, {"length"}),
    "D05": ("03", 2, {"content"}),
    "D06": ("03", 2, {"duplicate_key", "missing_key", "source_closure"}),
    "D07-generation": ("03", 2, {"missing_key", "extra_key", "source_closure"}),
    "D07-drain": ("03", 2, {"source_closure"}),
    "D08-cross": ("04", 2, {"contested", "unclaimed", "cross_flow"}),
    "D08-ok": ("10", 0, set()),
    "D08-ok-reverse": ("10", 0, set()),
    "D08-conflict": ("04", 2, {"contested", "unclaimed", "order", "back_reference"}),
    "D08-conflict-reverse": ("04", 2, {"contested", "unclaimed", "order", "back_reference"}),
    "D09": ("05", 2, {"readback"}),
    "D10": ("06", 2, {"main_unavailable_or_conflicting"}),
    "D11": ("attempt", 1, {"confirmed_attempt", "unknown"}),
    "D12": ("allowlist", 2, {"allowlist"}),
}


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.base = baseline()
        self.s = self.base.candidate

    def test_all_vectors_and_actual_calls(self):
        cases = list(vectors())
        self.assertEqual([name for name, _ in cases], list(EXPECTED))
        for name, batch in cases:
            with self.subTest(name=name):
                # Observe calls outside the mutable journal, including any later undone.
                calls = []
                original = Journal.consume

                def observe(log, pair):
                    calls.append((tuple(log.steps), pair))
                    original(log, pair)

                with patch.object(Journal, "consume", observe):
                    result = reconcile(batch)
                log = result.journal
                self.assertEqual((result.stage, result.code, log.reasons), EXPECTED[name])
                committed = sorted(batch.proposals) if not result.code else []
                self.assertEqual([pair for _, pair in calls], committed)
                self.assertEqual(log.consumed, committed)
                for steps, _ in calls:
                    self.assertLess(steps.index("snapshot"), steps.index("04/0"))
                    self.assertIn("10/0", steps)
                if result.stage in ("01", "03", "allowlist"):
                    self.assertNotIn("snapshot", log.steps)
                if result.stage == "04":
                    self.assertEqual(log.steps[-2:], ["snapshot", "04/2"])
                    self.assertFalse(any(step.startswith("05") for step in log.steps))
                if name == "D09":
                    self.assertEqual(log.steps[-2:], ["04/0", "05/2"])
                if name == "D10":
                    self.assertEqual(log.steps[-2:], ["05/0", "06/2"])

    def test_source_mutations_are_isolated(self):
        cases = dict(vectors())
        for name in ("D03", "D04", "D05", "D06"):
            self.assertEqual(len(cases[name].candidate.events), 4)
        self.assertEqual(cases["D03"].candidate.events, self.s.events)
        self.assertEqual(reconcile(cases["D02"]).journal.deltas, {B: 0, B1: 0, B2: 0})
        self.assertEqual(reconcile(cases["D03"]).journal.deltas, {C: 0})
        self.assertEqual(reconcile(cases["D06"]).journal.deltas, {B1: 2, B2: 0})
        for name, value in (("D04", b"1"), ("D05", b"13")):
            self.assertEqual(cases[name].candidate.events[-1].fields[-1].value, value)
        for name in ("D02", "D03", "D04", "D05", "D06"):
            self.assertEqual(cases[name].upstream, self.base.upstream)

    def test_full_tail_inventory_before_local_rejection(self):
        cases = dict(vectors())
        cross = reconcile(cases["D08-cross"]).journal
        self.assertEqual(cross.claims, {A2: (A1, B1), B2: ()})
        for suffix in ("", "-reverse"):
            good = cases["D08-ok" + suffix]
            bad = cases["D08-conflict" + suffix]
            self.assertEqual(bad, replace(good, proposals=tuple(
                Pair(B3, B2) if p.start == B3 else p for p in good.proposals)))
            for batch, owners, verdict in [
                (good, ((A1,), (B1,), (B3,)), "04/0"),
                (bad, ((A1,), (B1, B3), ()), "04/2"),
            ]:
                log = reconcile(batch).journal
                self.assertEqual(tuple(log.claims), (A2, B2, B4))
                self.assertEqual(tuple(log.claims.values()), owners)
                self.assertEqual(log.steps[log.steps.index("snapshot") + 1], verdict)

    def test_registration_and_independence(self):
        u = self.base.upstream
        for upstream in (replace(u, before_loss=False), replace(u, origin="")):
            self.assertEqual(reconcile(replace(self.base, upstream=upstream)).stage, "01")
        other = replace(self.s, registration=R._replace(window="window2"))
        self.assertEqual(reconcile(replace(self.base, candidate=other)).stage, "02")

    def test_creation_graph_and_closure(self):
        u = self.base.upstream
        for births in (u.births[:2], u.births + (u.births[1],),
                       (u.births[0], Birth(B, C, 1), Birth(C, B, 1)),
                       (u.births[0], Birth(B, A, 1), Birth(C, A, 1))):
            result = reconcile(replace(self.base, upstream=replace(u, births=births)))
            self.assertIn("upstream_closure", result.journal.reasons)
        for candidate in (
            replace(self.s, streams=(A, B, C, B)),
            replace(self.s, streams=(A, B, C, C._replace(generation=2))),
            replace(self.s, closures=self.s.closures[:2]),
            replace(self.s, closures=self.s.closures + self.s.closures[:1]),
            replace(self.s, closures=self.s.closures[:2] + (replace(self.s.closures[2], empty=False),)),
            replace(self.s, events=self.s.events[::-1]),
        ):
            self.assertEqual(reconcile(replace(self.base, candidate=candidate)).stage, "03")

    def test_field_contract(self):
        prefix = self.s.events[-1].fields[:-1]
        result = Field("result", b"12")
        for fields, reason in [
            ((), "presence"), ((replace(result, present=False),), "presence"),
            ((replace(result, complete=False),), "incomplete"),
            ((replace(result, kind="integer"),), "type"),
            ((result, result), "duplicate_field"),
            ((replace(result, value=b"012"),), "length"),
        ]:
            altered = last_fields(self.s, prefix + fields)
            verdict = reconcile(replace(self.base, candidate=altered))
            self.assertEqual(verdict.stage, "03")
            self.assertIn(reason, verdict.journal.reasons)

    def test_no_automatic_pairing_or_discard(self):
        a, b = self.base.proposals
        for proposals in ((a,), (a, a), (a, b, b), (a, Pair(B1, B1)),
                          (a, Pair(B1, B4)), (Pair(A1, B2), Pair(B1, A2))):
            log = reconcile(replace(self.base, proposals=proposals)).journal
            self.assertEqual(log.steps[-1], "04/2")
            self.assertFalse(log.consumed)

    def test_incomplete_upstream_commitment_blocks_even_if_candidate_agrees(self):
        u = self.base.upstream
        first = u.commitments[0]
        lock = replace(first, fields=tuple(
            (k, None if k == "phase" else v) for k, v in first.fields))
        invalid = replace(u, commitments=(lock,) + u.commitments[1:])
        event = self.s.events[0]
        observed = replace(event, fields=tuple(f for f in event.fields if f.name != "phase"))
        s = replace(self.s, events=(observed,) + self.s.events[1:])
        result = reconcile(replace(self.base, upstream=invalid, candidate=s))
        self.assertEqual(result.journal.reasons, {"schema"})
        self.assertEqual(result.stage, "03")

    def test_incomplete_proof_cannot_pass_comparison(self):
        result = reconcile(replace(self.base, unknown=True))
        self.assertEqual((result.stage, result.code), ("unknown", 2))
        self.assertFalse(result.journal.consumed)

    def test_loss_and_cut_never_default_to_zero(self):
        for counts in (Counts(None, 0), Counts(0, None), Counts(1, 0), Counts(0, 1)):
            for stage, batch in (
                ("03", replace(self.base, candidate=replace(self.s, source=counts))),
                ("04", replace(self.base, extract=counts)),
                ("05", replace(self.base, readback=replace(self.base.readback, write=counts))),
            ):
                result = reconcile(batch)
                self.assertEqual((result.stage, result.code), (stage, 2))
                self.assertFalse(result.journal.consumed)

    def test_readback_and_main_fail_closed(self):
        read = self.base.readback
        a, b = read.records
        for changed in (replace(read, records=(a, a)), replace(read, drained=False),
                        replace(read, independent=False), replace(read, records=(a,)),
                        replace(read, records=(a, b._replace(body=b"13"))),
                        replace(read, binding=read.binding._replace(transfer="other"))):
            self.assertEqual(reconcile(replace(self.base, readback=changed)).stage, "05")
        for batch in (replace(self.base, main=(a, a)), replace(self.base, projection_only=True)):
            self.assertEqual(reconcile(batch).stage, "06")

    def test_last_item_rejection_is_silent_and_atomic(self):
        out, err = StringIO(), StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = reconcile(dict(vectors())["D12"])
        self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
        self.assertEqual(vars(result.journal), dict(
            steps=["01/0", "02/0"], deltas={}, claims={}, consumed=[], reasons={"allowlist"}))

    def test_attempt_dominates_even_when_earlier_evidence_is_missing(self):
        result = reconcile(replace(self.base, main=None, confirmed_attempt=True, unknown=True))
        self.assertEqual(result.code, 1)
        self.assertEqual(result.journal.reasons,
                         {"main_unavailable_or_conflicting", "unknown", "confirmed_attempt"})
