"""Offline comparison of synthetic batches only. No external output sinks."""

from collections import Counter
from dataclasses import dataclass, field
from hashlib import sha256
from typing import NamedTuple

from .source import Candidate, Counts, Flow, Key, NAMES, RULES, Registration, Upstream, source_issues


class Pair(NamedTuple):
    start: Key
    end: Key


class Record(NamedTuple):
    pair: Pair
    body: bytes


class Binding(NamedTuple):
    registration: Registration
    source_close: str
    manifest: str
    transfer: str


@dataclass(frozen=True)
class Readback:
    binding: Binding
    records: tuple[Record, ...]
    drained: bool
    independent: bool
    write: Counts


@dataclass(frozen=True)
class Batch:
    upstream: Upstream
    candidate: Candidate
    proposals: tuple[Pair, ...]
    extract: Counts
    binding: Binding
    readback: Readback
    main: tuple[Record, ...] | None
    projection_only: bool = False
    confirmed_attempt: bool = False
    unknown: bool = False


@dataclass
class Journal:
    steps: list[str] = field(default_factory=list)
    deltas: dict[Flow | Key, int] = field(default_factory=dict)
    claims: dict[Key, tuple[Key, ...]] = field(default_factory=dict)
    consumed: list[Pair] = field(default_factory=list)
    reasons: set[str] = field(default_factory=set)

    def snapshot(self, claims):
        self.claims = {k: tuple(sorted(v)) for k, v in sorted(claims.items())}
        self.steps.append("snapshot")

    def decide(self, stage, issues):
        self.reasons.update(issues)
        self.steps.append(f"{stage}/{2 if issues else 0}")
        return not issues

    def consume(self, pair):
        self.steps.append("consume")
        self.consumed.append(pair)


@dataclass(frozen=True)
class Result:
    stage: str
    code: int
    journal: Journal


def extract(batch, journal):
    rows = {e.key: {f.name: f.value for f in e.fields} for e in batch.candidate.events}
    starts = {k for k, row in rows.items() if row["phase"] == b"open"}
    ends = {k for k, row in rows.items() if row["phase"] == b"end"}

    # Include untouched tails and even invalid references. No filtering before freeze.
    claims = {k: [] for k in ends}
    for start, end in batch.proposals:
        claims.setdefault(end, []).append(start)
    journal.snapshot(claims)

    issues = set()
    if not batch.extract.proven_zero():
        issues.add("extract_counts")
    if len(rows) != len(starts) + len(ends):
        issues.add("unclassified")
    if Counter(p.start for p in batch.proposals) != Counter(starts):
        issues.add("start_coverage")
    if any(len(claims[k]) > 1 for k in ends):
        issues.add("contested")
    if any(not claims[k] for k in ends):
        issues.add("unclaimed")
    for start, end in batch.proposals:
        if start not in starts or end not in ends:
            issues.add("invalid_reference")
            continue
        if start.flow != end.flow:
            issues.add("cross_flow")
        if start.seq >= end.seq:
            issues.add("order")
        a, b = rows[start], rows[end]
        if (a.get("open_seq") != str(start.seq).encode("ascii")
                or any(a.get(k) != b.get(k) for k in ("open_seq", "abi", "number", "name"))):
            issues.add("back_reference")
        if "result" in a or not b.get("result", b"").isdigit():
            issues.add("return")
    if not journal.decide("04", issues):
        return None

    # Synthetic record format: full pair key plus the exact decimal return bytes.
    return tuple(Record(p, rows[p.end]["result"]) for p in sorted(batch.proposals))


def manifest(records):
    return Counter((r.pair, len(r.body), sha256(r.body).digest()) for r in records)


def reconcile(batch: Batch) -> Result:
    log = Journal()
    u, s = batch.upstream, batch.candidate

    def finish(stage, code):
        if batch.unknown:
            log.reasons.add("unknown")
            code = 2
        if batch.confirmed_attempt:
            log.reasons.add("confirmed_attempt")
            return Result("attempt", 1, log)
        return Result(stage, code, log)

    if not (u.before_loss and u.origin and s.origin and u.origin != s.origin):
        log.decide("01", {"shared_or_late_source"})
        return finish("01", 2)
    log.decide("01", set())
    binding = batch.binding
    if (u.registration.rules != RULES or u.registration != s.registration
            or binding.registration != u.registration
            or not all(binding) or not all(u.registration)):
        log.decide("02", {"registration"})
        return finish("02", 2)
    log.decide("02", set())

    # Never copy a rejected name, value or prefix of the batch into the journal.
    if (any(f.name not in NAMES for e in s.events for f in e.fields)
            or any(k not in NAMES for e in u.commitments for k, _ in e.fields)):
        log.reasons.add("allowlist")
        return finish("allowlist", 2)
    if not log.decide("03", source_issues(u, s, log.deltas)):
        return finish("03", 2)
    records = extract(batch, log)
    if records is None:
        return finish("04", 2)

    expected = manifest(records)
    read = batch.readback
    issues = set()
    if not (read.drained and read.independent and read.binding == binding):
        issues.add("write_closure")
    if not read.write.proven_zero():
        issues.add("write_counts")
    if manifest(read.records) != expected:
        issues.add("readback")
    if not log.decide("05", issues):
        return finish("05", 2)

    if not batch.main or batch.projection_only or Counter(batch.main) != Counter(records):
        log.decide("06", {"main_unavailable_or_conflicting"})
        return finish("06", 2)
    log.decide("06", set())
    if batch.confirmed_attempt or batch.unknown:
        return finish("unknown", 2)

    # The validated extraction is immutable. Commit only after the whole comparison.
    log.decide("10", set())
    for record in records:
        log.consume(record.pair)
    return finish("10", 0)
