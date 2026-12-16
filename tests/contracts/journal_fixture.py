"""Author synthetic source histories outside the verifier. Never repair an incoming proof."""
from copy import deepcopy
from dataclasses import asdict

from recovery import STREAMS
from test_vectors import digest


def journal_fixture(source, *, prior=None, status_at=None):
    """Create test-only read views. Preserve old barriers when extending a journal."""
    s = source
    state, ticket = s.outcome
    binding = asdict(ticket)
    records = {p: dict(position=p, kind="MARKER", identity=f"marker-{p}", content=None)
               for p in s.committed}
    if prior:
        for entry in prior.records:
            if entry["kind"] == "BARRIER":
                records[entry["position"]] = deepcopy(entry)

    def record(pos, kind, identity, content):
        if pos in records:
            records[pos] = dict(position=pos, kind=kind, identity=identity, content=deepcopy(content))

    record(s.outcome_at, "OUTCOME", ticket.ref, dict(state=state, binding=binding))
    for item in s.matches:
        record(item["position"], "MATCH", item["match"], item)
    if s.status not in ("OPEN", "ABSENT"):
        s.status_at = s.barrier - 1 if status_at is None else status_at
        record(s.status_at, "STATUS", "O1", dict(status=s.status, binding=binding))
    record(s.barrier, "BARRIER", f"barrier-{s.barrier}",
           dict(revision=s.revision, binding=binding, query=s.query))
    s.records = tuple(records[p] for p in s.committed)
    s.applied = {name: (s.generation, s.watermark) for name in STREAMS}
    s.anchor = digest(s.records)
    return s
