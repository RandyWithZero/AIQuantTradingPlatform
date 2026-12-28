"""Evidence retained outside T4 for the two fixed QA-03 recovery traces only."""

from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING

from backend.simulator.proof import QUERY, packet, project, record

from .contracts import digest
from .ledger import HistoryError

if TYPE_CHECKING:
    from backend.simulator.source import Checkpoint


def _require(condition, reason):
    if not condition:
        raise HistoryError(reason)


@dataclass(frozen=True)
class Recovery:
    case: str
    database: tuple
    owners: tuple
    call_xid: str
    recover_xmin: str
    recover_tip: str
    mapping_xid: str
    first: "Checkpoint"
    rejected: "Checkpoint"
    mapped: "Checkpoint"
    rejected_digest: str
    complete_digest: str

    @property
    def watermark(self):
        _require(self.case in ("S07", "S08"), "T4_RECOVERY_CASE")
        return 11 if self.case == "S07" else 9

    def verify_history(self, tx, anchor, applied):
        """Check the control version kept before H7, then the exact T3 insert."""
        db = tx.db
        database = db.execute("""
            SELECT current_database(), oid, pg_postmaster_start_time()::text, current_schema(),
                   'oms_control'::regclass::oid, 'oms_fact'::regclass::oid, 'oms_audit'::regclass::oid
            FROM pg_database WHERE datname=current_database()
        """).fetchone()
        _require(digest(database) == digest(self.database), "T4_RECOVERY_DATABASE")
        for xid, status in ((self.call_xid, "aborted"), (self.mapping_xid, "committed")):
            _require(type(xid) is str and xid.isdecimal() and 0 < int(xid) < 2**64
                     and str(int(xid)) == xid
                     and db.execute("SELECT pg_xact_status(%s::xid8)", (xid,)).fetchone() == (status,),
                     "T4_RECOVERY_TRANSACTION")
        audits = db.execute("""SELECT action,result,snapshot,after_hash,xmin::text
                               FROM oms_audit ORDER BY seq""").fetchall()
        _require(anchor[0] == 5 and type(applied) is int and applied >= 0
                 and tx.revision == len(audits) == 5 + applied
                 and [a[:2] for a in audits[:5]] == [
                     ("T1", "OK"), ("RECEIVE", "OK"), ("T2", "OK"),
                     ("RECOVER", "UNKNOWN"), ("T3", "ACCEPTED")], "T4_RECOVERY_SEQUENCE")
        ids = [a[4] for a in audits]
        _require(len(set(ids)) == len(ids) and str(int(self.call_xid) & 0xffffffff) not in ids
                 and ids[3] == self.recover_xmin and audits[3][3] == self.recover_tip
                 and ids[4] == str(int(self.mapping_xid) & 0xffffffff)
                 and db.execute("SELECT xmin::text FROM oms_control").fetchall() == [(ids[-1],)],
                 "T4_RECOVERY_TRANSACTION")
        prior = tuple(db.execute("""SELECT kind,xmin::text FROM oms_fact
                                    WHERE kind NOT IN ('mapping','qa03_spend') ORDER BY kind"""))
        _require(prior == self.owners, "T4_RECOVERY_OWNERS")
        # Replay every state and addition. Only the initial UNKNOWN may carry since.
        _require(tx.state.get("frozen") is True and "since" in tx.state and tx.state["since"] is None
                 and type(tx.get("attempt")) is dict, "T4_HOLD")
        state = dict(status="PENDING", frozen=False, since=None, lease=tx.get("attempt")["lease"],
                     reserved=10000, last_time=None, watermark=0, deliveries=0)
        steps = [
            (["originals", "binding", "reserve"], {}),
            (["work"], dict(status="READY")),
            (["attempt", "attempt_hash", "consumed_by"], dict(status="ATTEMPTED")),
            ([], dict(status="UNKNOWN", frozen=True, since=tx.get("attempt")["claimed_at"])),
            (["mapping"], dict(status="OPEN", since=None, watermark=self.watermark)),
        ]
        facts = {}
        for (_, _, snapshot, _, _), (kinds, changes) in zip(audits[:5], steps, strict=True):
            state.update(changes)
            _require(all(k in tx.facts for k in kinds), "T4_HOLD")
            facts.update((k, tx.facts[k]) for k in kinds)
            expected = dict(state=state, contents=digest([state, facts]),
                            additions=[[k, "one"] for k in kinds])
            _require(digest(snapshot) == digest(expected), "T4_RECOVERY_STATE")
        if applied:
            state.update(status="FILLED", reserved=0)
            receipts = db.execute("SELECT n,xmin::text FROM t4_receipt ORDER BY n").fetchall()
            for n, (action, code, snap, _, xid) in enumerate(audits[5:], 1):
                _require((action, code) == ("T4", "BOOKED" if n == 1 else "DUPLICATE")
                         and len(receipts) >= n and receipts[n - 1] == (n, xid)
                         and snap["additions"] == ([["qa03_spend", "qa-e1"]] if n == 1 else [])
                         and digest(snap["state"]) == digest(state)
                         and snap["contents"] == digest([state, tx.facts]), "T4_RECOVERY_PREFIX")
        _require(digest(tx.state) == digest(state), "T4_HOLD")

    def verify_source(self, t4, cut, final_checkpoint, revision):
        """A rejected transport copy still consumes one durable barrier position."""
        from backend.simulator.source import Checkpoint, read_committed

        w = self.watermark
        ticket = t4.origin.attempt
        _require(t4.execution_id == "qa-e1" and t4.checkpoint.revision == 4
                 and cut.checkpoint == (t4.checkpoint if final_checkpoint is None else final_checkpoint)
                 and len(cut.records) == 11 + int(final_checkpoint is not None), "T4_RECOVERY_CUT")
        mapped_rev = 4 if self.case == "S07" else 3
        for point, rev in ((self.first, 1), (self.rejected, mapped_rev - 1), (self.mapped, mapped_rev)):
            _require(type(point) is Checkpoint and type(point.revision) is int
                     and point.revision == rev, "T4_H7_CHECKPOINT")
            reread = read_committed(t4.root, t4.config, t4.origin, t4.resolve, "oms", ticket.ref,
                                    retained=(point,))
            _require(reread == cut, "T4_H7_CHANGED")
        binding = asdict(ticket)
        prefix = [record(i, "MARKER", f"marker-{i}", None) for i in range(1, 7)]
        prefix.append(record(7, "OUTCOME", ticket.ref, dict(state="ACCEPTED", binding=binding)))
        _require(digest(cut.records[:7]) == digest(prefix), "T4_H7_ORIGIN")
        self.verify_barriers(cut.records[:w], binding)
        _, fill, done = cut.callbacks
        pos = 8 if self.case == "S07" else 10
        _require(fill.position == pos and done.position == pos + 1
                 and cut.records[pos - 1]["kind"] == "MATCH"
                 and cut.records[pos - 1]["identity"] == f"match-{pos}"
                 and cut.records[pos]["kind"] == "STATUS", "T4_H7_FILL")
        streams = project(cut.records[:11], 10)
        _require(streams["positions"] == [["SYNTH", 10]] and streams["balances"] == [["USD", "900.00"]]
                 and streams["unsettled"] == [["USD", "0.00"]] and not streams["corrections"]
                 and streams["orders"][0]["leaves"] == 0, "T4_H7_ECONOMICS")
        if final_checkpoint is not None:
            last = cut.records[-1]
            observed = last["content"]["revision"]
            _require(type(final_checkpoint) is Checkpoint and final_checkpoint.revision == 5
                     and type(observed) is int and (revision is None or observed == revision)
                     and digest(last) == digest(record(12, "BARRIER", "barrier-12",
                                                       dict(revision=observed, binding=binding, query=QUERY))),
                     "T4_FINAL_BARRIER")

    def verify_barriers(self, records, binding):
        w = self.watermark
        _require(len(records) == w, "T4_H7_BARRIER")
        for pos in (w - 1, w):
            barrier = record(pos, "BARRIER", f"barrier-{pos}",
                             dict(revision=4, binding=binding, query=QUERY))
            _require(digest(records[pos - 1]) == digest(barrier), "T4_H7_BARRIER")
        bad = packet(records[:-1], 10)
        if self.case == "S07":
            bad = replace(bad, pages=bad.pages[:2] + bad.pages[3:])
        else:
            bad = replace(bad, manifest=dict(bad.manifest, prefix="wrong"))
        _require(self.rejected_digest == digest(asdict(bad)), "T4_H7_REJECTED")
        good = packet(records, 10)
        _require(self.complete_digest == digest(asdict(good)), "T4_H7_COMPLETE")
