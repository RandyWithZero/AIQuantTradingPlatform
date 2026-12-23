"""The two inventories are authored separately and share only pre-bound keys."""

from dataclasses import replace

from .source import (
    Birth, Candidate, Close, Commitment, Counts, Event, Field, Flow, Key,
    Registration, Upstream,
)
from .validator import Batch, Binding, Pair, Readback, Record

R = Registration("synthetic", "run1", "instance1", "window1", "ascii-split-v1")
A, B, C = Flow(R, "A", 1, 1), Flow(R, "B", 2, 2), Flow(R, "C", 3, 1)
A1, A2 = Key(A, 1), Key(A, 2)
B1, B2, B3, B4 = (Key(B, i) for i in range(1, 5))


def upstream(double=False):
    def lock(key, phase, ref, result):
        return Commitment(key, (
            ("phase", phase), ("time", b"50"), ("unit", b"us"),
            ("abi", b"test"), ("number", b"7"), ("name", b"sample"),
            ("open_seq", ref), ("result", result),
        ))

    expected = (
        lock(A1, b"open", b"1", None), lock(A2, b"end", b"1", b"0"),
        lock(B1, b"open", b"1", None), lock(B2, b"end", b"1", b"12"),
    )
    if double:
        expected += (lock(B3, b"open", b"3", None), lock(B4, b"end", b"3", b"12"))
    n = 4 if double else 2
    return Upstream(
        R, "pre-loss", True,
        (Birth(A, None, 0), Birth(B, A, 1), Birth(C, A, 2)),
        (Close(A, 2, 1, 2, False, True), Close(B, n, 1, n, False, True),
         Close(C, 0, None, None, True, True)),
        expected,
    )


def candidate(double=False):
    def event(key, ref, value=None):
        fields = (
            Field("time", b"50"), Field("unit", b"us"), Field("number", b"7"),
            Field("name", b"sample"), Field("abi", b"test"), Field("open_seq", ref),
            Field("phase", b"open" if value is None else b"end"),
        )
        if value is not None:
            fields += (Field("result", value),)
        return Event(key, fields)

    events = (event(A1, b"1"), event(A2, b"1", b"0"),
              event(B1, b"1"), event(B2, b"1", b"12"))
    b_close = Close(B, 2, 1, 2, False, True)
    if double:
        events += (event(B3, b"3"), event(B4, b"3", b"12"))
        b_close = Close(B, 4, 1, 4, False, True)
    return Candidate(
        R, "visible", (A, B, C),
        (Close(A, 2, 1, 2, False, True), b_close, Close(C, 0, None, None, True, True)),
        events, Counts(0, 0),
    )


def baseline(double=False):
    binding = Binding(R, "closed1", "manifest1", "transfer1")
    proposals = (Pair(A1, A2), Pair(B1, B2))
    sealed = (Record(Pair(A1, A2), b"0"), Record(Pair(B1, B2), b"12"))
    main = (Record(Pair(A1, A2), b"0"), Record(Pair(B1, B2), b"12"))
    if double:
        proposals += (Pair(B3, B4),)
        sealed += (Record(Pair(B3, B4), b"12"),)
        main += (Record(Pair(B3, B4), b"12"),)
    return Batch(upstream(double), candidate(double), proposals, Counts(0, 0), binding,
                 Readback(binding, sealed, True, True, Counts(0, 0)), main)


def without(s, flow):
    return replace(s, streams=tuple(f for f in s.streams if f != flow),
                   closures=tuple(c for c in s.closures if c.flow != flow),
                   events=tuple(e for e in s.events if e.key.flow != flow))


def last_fields(s, fields):
    return replace(s, events=s.events[:-1] + (Event(s.events[-1].key, fields),))


def vectors():
    base = baseline()
    s = base.candidate
    fields = s.events[-1].fields
    yield "D00", base
    yield "D01", replace(base, upstream=replace(base.upstream, origin=s.origin))
    yield "D02", replace(base, candidate=without(s, B))
    yield "D03", replace(base, candidate=without(s, C))
    for case, value in (("D04", b"1"), ("D05", b"13")):
        yield case, replace(base, candidate=last_fields(s, fields[:-1] + (Field("result", value),)))
    yield "D06", replace(base, candidate=replace(s, events=s.events[:3] + (s.events[2],)))
    stale = replace(s.events[-1], key=Key(B._replace(generation=1), 2))
    yield "D07-generation", replace(base, candidate=replace(s, events=s.events[:3] + (stale,)))
    unclosed = (s.closures[0], replace(s.closures[1], drained=False), s.closures[2])
    yield "D07-drain", replace(base, candidate=replace(s, closures=unclosed))
    yield "D08-cross", replace(base, proposals=(Pair(A1, A2), Pair(B1, A2)))
    positive = baseline(double=True)
    conflict = replace(positive, proposals=positive.proposals[:2] + (Pair(B3, B2),))
    for label, batch in (("ok", positive), ("conflict", conflict)):
        yield "D08-" + label, batch
        yield "D08-" + label + "-reverse", replace(batch, proposals=batch.proposals[::-1])
    damaged = (base.readback.records[0], Record(Pair(B1, B2), b"1"))
    yield "D09", replace(base, readback=replace(base.readback, records=damaged))
    yield "D10", replace(base, main=None)
    yield "D11", replace(base, confirmed_attempt=True, unknown=True)
    extra = Field("outside", b"synthetic-marker")
    yield "D12", replace(base, candidate=last_fields(s, fields + (extra,)))
