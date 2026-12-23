"""Closed, in-memory synthetic schema. No trace adapter or file reader."""

from collections import Counter
from dataclasses import dataclass
from typing import NamedTuple


class Registration(NamedTuple):
    capture: str
    run: str
    instance: str
    window: str
    rules: str


class Flow(NamedTuple):
    registration: Registration
    stream: str
    tid: int
    generation: int


class Key(NamedTuple):
    flow: Flow
    seq: int


class Birth(NamedTuple):
    flow: Flow
    parent: Flow | None
    creation: int


@dataclass(frozen=True)
class Close:
    flow: Flow
    total: int
    first: int | None
    last: int | None
    empty: bool
    drained: bool


@dataclass(frozen=True)
class Commitment:
    key: Key
    # A value of None commits to absence. All other values are original bytes.
    fields: tuple[tuple[str, bytes | None], ...]


@dataclass(frozen=True)
class Upstream:
    registration: Registration
    origin: str
    before_loss: bool
    births: tuple[Birth, ...]
    closures: tuple[Close, ...]
    commitments: tuple[Commitment, ...]


@dataclass(frozen=True)
class Field:
    name: str
    value: bytes
    present: bool = True
    complete: bool = True
    kind: str = "ascii"


@dataclass(frozen=True)
class Event:
    key: Key
    fields: tuple[Field, ...]


@dataclass(frozen=True)
class Counts:
    lost: int | None
    cut: int | None

    def proven_zero(self):
        return all(type(n) is int and n == 0 for n in (self.lost, self.cut))


@dataclass(frozen=True)
class Candidate:
    registration: Registration
    origin: str
    streams: tuple[Flow, ...]
    closures: tuple[Close, ...]
    events: tuple[Event, ...]
    source: Counts


NAMES = {"phase", "time", "unit", "abi", "number", "name", "open_seq", "result"}
RULES = "ascii-split-v1"


def lifecycle(u):
    """Each creation must be unique and reachable from the one root."""
    flows = [b.flow for b in u.births]
    roots = [b.flow for b in u.births if b.parent is None]
    if (len(roots) != 1 or len(set(flows)) != len(flows)
            or any((b.parent is None) != (b.creation == 0) for b in u.births)
            or any(f.generation < 1 for f in flows)
            or len({(b.parent, b.creation) for b in u.births}) != len(flows)
            or len({(f.tid, f.generation) for f in flows}) != len(flows)
            or any(f.registration != u.registration for f in flows)):
        return False
    reached = set(roots)
    while len(reached) < len(flows):
        children = {b.flow for b in u.births if b.parent in reached} - reached
        if not children:
            return False
        reached.update(children)
    return True


def closed(flows, closures, keys):
    if Counter(c.flow for c in closures) != Counter(flows):
        return False
    if any(k.flow not in flows for k in keys):
        return False
    for c in closures:
        seq = [k.seq for k in keys if k.flow == c.flow]
        # Only the synthetic ruleset promises consecutive per-flow sequence IDs.
        if seq != list(range(1, len(seq) + 1)):
            return False
        if c.drained is not True or type(c.empty) is not bool or type(c.total) is not int:
            return False
        if c.empty != (len(seq) == 0) or c.total != len(seq):
            return False
        if (c.first, c.last) != ((1, len(seq)) if seq else (None, None)):
            return False
    return True


def compare_fields(expected, observed):
    issues = set()
    lock = dict(expected)
    if (len(expected) != len(NAMES) or lock.keys() != NAMES
            or lock["phase"] not in (b"open", b"end")
            or any(not lock[name] for name in NAMES - {"result"})
            or (lock["result"] is None) != (lock["phase"] == b"open")):
        return {"schema"}
    actual = {f.name: f for f in observed}
    if len(actual) != len(observed):
        issues.add("duplicate_field")
    for name, raw in expected:
        field = actual.get(name)
        if raw is None:
            if field is not None:
                issues.add("presence")
            continue
        if field is None or field.present is not True:
            issues.add("presence")
        elif field.complete is not True:
            issues.add("incomplete")
        elif (field.kind != "ascii" or type(field.value) is not bytes
              or type(raw) is not bytes or not raw.isascii()):
            issues.add("type")
        elif len(field.value) != len(raw):
            issues.add("length")
        elif raw != field.value:
            issues.add("content")
    return issues


def differences(expected, observed):
    """Keep each deficit and surplus, including equal-total substitutions."""
    counts = Counter(observed)
    return {key: counts[key] for key in expected | counts.keys()
            if key not in expected or counts[key] != 1}


def source_issues(u: Upstream, s: Candidate, deltas):
    failures = set()
    flows = [b.flow for b in u.births]
    expected = [e.key for e in u.commitments]
    seen = [e.key for e in s.events]
    if not lifecycle(u) or not closed(flows, u.closures, expected):
        return {"upstream_closure"}
    for kind, required, observed in (("stream", set(flows), s.streams),
                                     ("key", set(expected), seen)):
        changes = differences(required, observed)
        deltas.update(changes)
        for key, count in changes.items():
            if count == 0:
                failures.add("missing_" + kind)
            if key not in required:
                failures.add("extra_" + kind)
            if count > 1:
                failures.add("duplicate_" + kind)
    if not closed(flows, s.closures, seen):
        failures.add("source_closure")
    if not s.source.proven_zero():
        failures.add("source_counts")

    locked = {e.key: e.fields for e in u.commitments}
    for event in s.events:
        if event.key in locked and event.key not in deltas:
            failures.update(compare_fields(locked[event.key], event.fields))
    return failures
