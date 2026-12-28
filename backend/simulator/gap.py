"""S14 only. Physical commit order is independent of the H7 position order."""

import json
import os
from copy import deepcopy
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.core.contracts import digest
from .evidence import Attempt, Config, Grant, Origin, integer, require
from .gateway import Gateway, Outcome, _Journal, _authorize
from .proof import QUERY, Snapshot, packet, record
from .source import Checkpoint, _Writer, _frames, _key, _transaction

_LATEST = object()


@dataclass(frozen=True)
class Commit:
    commit_id: str
    pending_id: str
    phase: str
    attempt: Attempt
    rows: tuple[dict, ...]  # ordinal within this commit, never sorted on disk
    callbacks: tuple = ()


@dataclass(frozen=True)
class GapCut:
    checkpoint: Checkpoint
    commits: tuple[Commit, ...]
    records: tuple[dict, ...]
    outcome: Outcome | None

    @property
    def callbacks(self):
        return tuple(cb for c in self.commits for cb in c.callbacks)

    @property
    def acceptances(self):
        # No negative conclusion from an unresolved call. Scan physical history.
        require(self.outcome is not None, "SOURCE_UNDECIDED")
        return sum(row["kind"] == "OUTCOME" and row["content"]["state"] == "ACCEPTED"
                   for commit in self.commits for row in commit.rows)

    def snapshot(self):
        require(self.outcome is not None, "SOURCE_UNDECIDED")
        rows = deepcopy(self.records)
        if self.commits[-1].phase == "SEALED_UNACCEPTED":
            # A gap is not a manifest. Never invent the missing marker or seven pages.
            return Snapshot(dict(barrier=3, watermark=0, revision=rows[-1]["content"]["revision"]),
                            [], list(rows))
        return packet(rows, 10)


def _encode(commit):
    return json.dumps(asdict(commit), sort_keys=True, separators=(",", ":")).encode()


def _seal_rows(ticket, revision):
    require(integer(revision), "INVALID_REVISION")
    return (record(2, "OUTCOME", ticket.ref, dict(state="SEALED_UNACCEPTED", binding=asdict(ticket))),
            record(3, "BARRIER", "barrier-3", dict(binding=asdict(ticket), query=QUERY, revision=revision)))


def _decode(origin, frames, as_of=_LATEST):
    """Validate every physical frame including the tail after a historical cut."""
    require(1 <= len(frames) <= 3, "GAP_HISTORY")
    if as_of is not _LATEST:
        require(type(as_of) is Checkpoint and integer(as_of.revision, 1)
                and as_of.revision <= len(frames) and type(as_of.tip) is str, "GAP_CHECKPOINT")
    tip = digest(_key(origin))
    history, marks = [], []
    phases = ("PENDING", "SEALED_UNACCEPTED", "LATE_MARKER")
    for n, raw in enumerate(frames, 1):
        data = json.loads(raw)
        require(type(data) is dict and data.get("callbacks") == []
                and type(data.get("rows")) is list and type(data.get("attempt")) is dict,
                "GAP_FRAME")
        bound = data["attempt"]
        ticket = Attempt(**dict(bound, scope=tuple(bound["scope"]), grant=Grant(**bound["grant"])))
        require(ticket == origin.attempt and digest(bound) == origin.attempt_digest, "GAP_ATTEMPT")
        identity = data["commit_id"]
        require(type(identity) is str and len(identity) == 32 and bytes.fromhex(identity).hex() == identity
                and all(c.commit_id != identity for c in history), "GAP_COMMIT_ID")
        pending = history[0].commit_id if history else identity
        rows = tuple(data["rows"])
        if n == 1:
            require(not rows, "GAP_PENDING")
        elif n == 2:
            require(len(rows) == 2, "GAP_SEAL")
            revision = rows[1]["content"]["revision"]
            require(digest(rows) == digest(_seal_rows(ticket, revision)), "GAP_SEAL")
            for row in rows:
                binding = row["content"]["binding"]
                binding["scope"] = tuple(binding["scope"])
        else:
            require(digest(rows) == digest((record(1, "MARKER", "marker-1", None),)), "GAP_MARKER")
        commit = Commit(identity, pending, phases[n - 1], ticket, rows)
        # Exact wire comparison covers the whole original ticket, pending FK,
        # phase, ordinals and types. Unrecognised rows or callbacks cannot hide.
        require(_encode(commit) == raw, "GAP_BINDING")
        history.append(commit)
        tip = digest([tip, n, raw.hex()])
        marks.append(Checkpoint(n, tip))
    mark = marks[-1] if as_of is _LATEST else as_of
    require(marks[mark.revision - 1] == mark, "GAP_CHECKPOINT")
    commits = tuple(history[:mark.revision])
    records = tuple(sorted((r for c in commits for r in c.rows), key=lambda r: r["position"]))
    outcome = None
    if mark.revision >= 2:
        row = commits[1].rows[0]
        outcome = Outcome(row["content"]["state"], row["identity"], row["position"], None, None)
    return GapCut(mark, commits, records, outcome)


def read_gap(directory, config, origin, resolve, session, ref, *, retained, as_of=_LATEST):
    """Pin the latest known head even when requesting an earlier physical cut."""
    require(type(config) is Config, "CONFIG_UNSAFE")
    config.check()
    _authorize(resolve, session, "read")
    require(type(origin) is Origin, "SOURCE_REFERENCE")
    intent, _ = origin.bind()
    require(intent["payload"]["qty"] == "10", "GAP_QUANTITY")
    require(type(ref) is str and ref == origin.attempt.ref, "SOURCE_REFERENCE")
    with _transaction(Path(directory).absolute(), "ro") as db:
        frames, _, _ = _frames(db, origin, retained)
        return _decode(origin, frames, as_of)


class _GapWriter(_Writer):
    frames = ()

    def _current(self, db, local):
        frames, rev, tip = _frames(db, self.origin)
        require(rev == self.revision and frames == self.frames, "SOURCE_CHANGED")
        expected = _Journal()
        if frames:
            cut = _decode(self.origin, frames)
            expected = _Journal(cut.records, (), cut.outcome)
        require(expected == local and expected.fingerprint() == local.fingerprint(), "SOURCE_CHANGED")
        return tip

    def append(self, old, new):
        raise ValueError("GAP_ONLY")

    def write(self, local, phase, rows, prior):
        require(not self.stopped and self.pid == os.getpid(), "SOURCE_STOPPED")
        self.stopped = True
        with _transaction(self.root, "rw") as db:
            tip = self._current(db, local)
            require((self.revision == 0 and prior is None) or
                    (type(prior) is Checkpoint and integer(prior.revision, 1) and type(prior.tip) is str
                     and prior == Checkpoint(self.revision, tip)), "GAP_CHECKPOINT")
            # Local transaction label, generated inside this write, not a DB xid.
            identity, = db.execute("SELECT lower(hex(randomblob(16)))").fetchone()
            pending = json.loads(self.frames[0])["commit_id"] if self.frames else identity
            raw = _encode(Commit(identity, pending, phase, self.origin.attempt, rows))
            frames = (*self.frames, raw)
            cut = _decode(self.origin, frames)
            self._insert(db, tip, raw)
        self.frames, self.revision = frames, len(frames)
        new = _Journal(cut.records, (), cut.outcome)
        with _transaction(self.root, "ro") as db:
            self._current(db, new)
        self.stopped = False
        return new


class GapGateway(Gateway):
    """Opt-in BEFORE_ACCEPT experiment. Never opens a writer on an old directory."""

    def __init__(self, config, origin, local, review, resolve, *, source_dir):
        super().__init__(config, origin, local, review, resolve, fault="BEFORE_ACCEPT")
        self._check_local()
        require(self._quantity == 10, "GAP_QUANTITY")
        self._source = _GapWriter(source_dir, origin)

    def _check(self):
        # The normal Gateway assumes records[position - 1] exists. Here validate
        # the exact physical prefix and its logical projection under that same lock.
        self._source.check(self._journal)
        require(self._journal.fingerprint() == self._anchor, "SOURCE_CHANGED")

    def _write(self, phase, rows, prior):
        journal = self._source.write(self._journal, phase, rows, prior)
        self._journal, self._anchor = journal, journal.fingerprint()

    def _record_pending(self):
        # Called by Gateway.submit after the locked H3 check, before timeout.
        self._write("PENDING", (), None)

    def seal(self, session, ticket, *, revision, pending):
        with self._lock:
            self._authorize(session, "seal")
            self._bound(ticket)
            require(self._source.revision == 1 and self._fence_reason == "UNKNOWN", "GAP_NOT_PENDING")
            self._write("SEALED_UNACCEPTED", _seal_rows(ticket, revision), pending)
            return self._journal.outcome

    def commit_marker(self, session, ticket, *, sealed):
        with self._lock:
            self._authorize(session, "control")
            self._bound(ticket)
            require(self._source.revision == 2, "GAP_NOT_SEALED")
            self._write("LATE_MARKER", (record(1, "MARKER", "marker-1", None),), sealed)

    def query(self, session, ref, revision):
        """The barrier was already committed with the seal. Never append a fourth row."""
        with self._lock:
            self._authorize(session, "read")
            if not self._lookup(ref):
                return None
            require(integer(revision) and self._journal.records[-1]["content"]["revision"] == revision,
                    "GAP_REVISION")
            return _decode(self._origin, self._source.frames).snapshot()

    def complete(self, session, ref, snapshot, revision):
        with self._lock:
            self._authorize(session, "read")
            if not self._lookup(ref) or self._source.revision != 3:
                return False
            if (type(snapshot) is not Snapshot or not integer(revision)
                    or self._journal.records[-1]["content"]["revision"] != revision):
                return False
            expected = packet(self._journal.records, self._quantity)
            try:
                return digest(asdict(snapshot)) == digest(asdict(expected))
            except (ValueError, TypeError, RecursionError):
                return False
