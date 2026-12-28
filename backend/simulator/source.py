"""Single-experiment source log. Only the original Gateway owns a writer."""

import json
import os
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path

from backend.core.contracts import decode, digest
from .evidence import Config, DOMAIN, Origin, integer, require
from .gateway import Callback, Outcome, _Journal, _authorize
from .proof import contiguous


@dataclass(frozen=True)
class Checkpoint:
    revision: int
    tip: str


@dataclass(frozen=True)
class Committed:
    checkpoint: Checkpoint
    outcome: Outcome
    callbacks: tuple[Callback, ...]
    records: tuple[dict, ...]


def _key(origin):
    # The original T2 input pins the read. No OMS mapping, receipt or expected outcome.
    binding = digest([origin.generation, asdict(origin.attempt), origin.signal.hex(),
                      origin.intent.hex(), origin.decision.hex()])
    return (*DOMAIN, origin.generation, origin.attempt.ref, binding)


@contextmanager
def _transaction(root, mode):
    # Both files use a rollback journal, on the same local filesystem. Never
    # create a replacement for either file after the one-time enrollment.
    def uri(name):
        return (root / name).as_uri() + "?mode=" + mode

    with closing(sqlite3.connect(uri("source.db"), uri=True, isolation_level=None)) as db:
        db.execute("ATTACH DATABASE ? AS guard", (uri("checkpoint.db"),))
        if mode == "ro":
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
        else:
            for schema in ("main", "guard"):
                require(db.execute(f"PRAGMA {schema}.journal_mode").fetchone() == ("delete",),
                        "SOURCE_MODE")
                db.execute(f"PRAGMA {schema}.synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
        # Closing rolls back on any error, including a failed COMMIT.
        yield db
        db.execute("COMMIT")


def _frame(old, new):
    require(new.outcome is not None and (old.outcome is None or old.outcome == new.outcome)
            and new.records[:len(old.records)] == old.records
            and new.events[:len(old.events)] == old.events, "SOURCE_REWRITE")
    # Persist exact callback envelopes. A notification can share a log position.
    added = [(c.callback_id, c.position, c.raw.hex()) for c in new.events[len(old.events):]]
    result = new.outcome
    terminal = None if old.outcome else (result.state, result.ref, result.position, result.order_id)
    return json.dumps([new.records[len(old.records):], added, terminal, new.cancelling],
                      sort_keys=True, separators=(",", ":")).encode()


def _restore(journal, raw, origin):
    rows, events, terminal, cancelling = json.loads(raw)
    require(type(rows) is list and type(events) is list and (rows or events)
            and type(cancelling) is bool, "SOURCE_FRAME")
    records = journal.records + tuple(rows)
    require(contiguous(records) == len(records), "SOURCE_GAP")
    for row in rows:
        if row["kind"] != "MARKER":
            ticket = row["content"]["binding"]
            require(digest(ticket) == origin.attempt_digest, "SOURCE_BINDING")
            ticket["scope"] = tuple(ticket["scope"])
    callbacks = list(journal.events)
    for identity, position, encoded in events:
        cb = Callback(identity, position, bytes.fromhex(encoded))
        event = decode(cb.raw, "ExecutionReport")
        p = event["payload"]
        require(type(identity) is str and identity and all(c.callback_id != identity for c in callbacks)
                and integer(position, 1) and position <= len(records)
                and p["intent_id"] == p["client_order_ref"] == origin.attempt.ref
                and event["causation_id"] == origin.attempt.grant.decision_event
                and p["source_sequence"] == str(len(callbacks) + 1), "SOURCE_CALLBACK")
        if p["event_kind"] == "FILL":
            match = records[position - 1]
            economics = {k: v for k, v in p.items() if k not in ("report_id", "source_sequence")}
            require(match["kind"] == "MATCH" and match["content"]["economics"] == economics,
                    "SOURCE_MATCH")
        callbacks.append(cb)
    outcome = journal.outcome
    if outcome is None:
        state, ref, position, order = terminal
        accepted = state == "ACCEPTED"
        require(state in ("ACCEPTED", "SEALED_UNACCEPTED") and ref == origin.attempt.ref
                and position == (7 if accepted else 2) and order == ("O1" if accepted else None)
                and len(callbacks) == int(accepted), "SOURCE_TERMINAL")
        row = records[position - 1]
        require(row["kind"] == "OUTCOME" and row["identity"] == ref
                and row["content"]["state"] == state, "SOURCE_TERMINAL")
        if accepted:
            response = callbacks[0]
            payload = decode(response.raw, "ExecutionReport")["payload"]
            require(payload["event_kind"] == "STATUS" and
                    (payload["status"], response.position) in (("ACK", 7), ("REJECTED", 8))
                    and response.position == len(records), "SOURCE_RESPONSE")
        outcome = Outcome(state, ref, position, order, callbacks[0] if accepted else None)
    new = _Journal(records, tuple(callbacks), outcome, cancelling)
    require(_frame(journal, new) == raw, "SOURCE_NONCANONICAL")
    return new


def _frames(db, origin, retained=()):
    return _read_log(db, _key(origin), retained)


def _read_log(db, key, retained=()):
    # One experiment has exactly one bound stream. Include every row so that
    # a conflicting binding or a tail with no checkpoint cannot be filtered out.
    head = db.execute("SELECT env,account,source,instance,generation,ref,binding,rev,tip "
                      "FROM guard.head").fetchall()
    require(type(retained) is tuple and len(retained) <= 1, "SOURCE_NO_CHECKPOINT")
    if retained:
        prior, = retained
        require(type(prior) is Checkpoint and integer(prior.revision, 1)
                and type(prior.tip) is str, "SOURCE_NO_CHECKPOINT")
    frames, rev, tip = [], 0, digest(key)
    for *domain, seq, raw in db.execute(
            "SELECT env,account,source,instance,generation,ref,binding,rev,body FROM frames ORDER BY rev"):
        require(tuple(domain) == key and integer(seq, 1) and seq == rev + 1
                and type(raw) is bytes, "SOURCE_GAP")
        rev, tip = seq, digest([tip, seq, raw.hex()])
        if retained and rev == prior.revision:
            require(tip == prior.tip, "SOURCE_PREFIX_CHANGED")
        frames.append(raw)
    require(head == [(*key, rev, tip)], "SOURCE_CHECKPOINT")
    require(not retained or rev >= prior.revision, "SOURCE_REGRESSED")
    return tuple(frames), rev, tip


def _load(db, origin, retained=()):
    frames, rev, tip = _frames(db, origin, retained)
    journal = _Journal()
    for raw in frames:
        journal = _restore(journal, raw, origin)
    return journal, rev, tip


def _create_log(db, key):
    columns = """env TEXT, account TEXT, source TEXT, instance TEXT, generation TEXT,
                 ref TEXT, binding TEXT, rev INTEGER"""
    db.execute(f"""CREATE TABLE frames({columns}, body BLOB,
                PRIMARY KEY(env,account,source,instance,generation,ref,rev)) WITHOUT ROWID""")
    db.execute(f"""CREATE TABLE guard.head({columns}, tip TEXT,
                PRIMARY KEY(env,account,source,instance,generation,ref)) WITHOUT ROWID""")
    db.execute("INSERT INTO guard.head VALUES (?,?,?,?,?,?,?,?,?)", (*key, 0, digest(key)))


def _append_log(db, key, rev, tip, raw):
    db.execute("INSERT INTO frames VALUES (?,?,?,?,?,?,?,?,?)", (*key, rev, raw))
    changed = db.execute("""UPDATE guard.head SET rev=?, tip=?
        WHERE env=? AND account=? AND source=? AND instance=? AND generation=?
          AND ref=? AND binding=? AND rev=? AND tip=?""",
                         (rev, digest([tip, rev, raw.hex()]), *key, rev - 1, tip))
    require(changed.rowcount == 1, "SOURCE_HEAD_MOVED")


class _Writer:
    def __init__(self, directory, origin):
        self.root = Path(directory).absolute()
        self.root.mkdir(mode=0o700)  # exclusive, including after an incomplete enrollment
        self.origin = origin
        self.pid = os.getpid()
        self.stopped = False
        self.revision = 0
        with _transaction(self.root, "rwc") as db:
            _create_log(db, _key(origin))

    def _current(self, db, local):
        durable, rev, tip = _load(db, self.origin)
        require(rev == self.revision and durable == local and durable.fingerprint() == local.fingerprint(),
                "SOURCE_CHANGED")
        return tip

    def check(self, local):
        require(not self.stopped and self.pid == os.getpid(), "SOURCE_STOPPED")
        try:
            with _transaction(self.root, "ro") as db:
                self._current(db, local)
        except BaseException:
            self.stopped = True
            raise

    def append(self, old, new):
        require(not self.stopped and self.pid == os.getpid(), "SOURCE_STOPPED")
        self.stopped = True  # Includes lost commit returns. Only a clean readback reopens this writer.
        raw = _frame(old, new)
        require(_restore(old, raw, self.origin) == new, "SOURCE_FRAME")
        with _transaction(self.root, "rw") as db:
            tip = self._current(db, old)
            self._insert(db, tip, raw)
        self.revision += 1
        with _transaction(self.root, "ro") as db:
            self._current(db, new)
        self.stopped = False

    def _insert(self, db, tip, raw):
        _append_log(db, _key(self.origin), self.revision + 1, tip, raw)


def read_committed(directory, config, origin, resolve, session, ref, *, retained):
    """Fresh read-only connection. Missing evidence never authorizes a new attempt."""
    require(type(config) is Config, "CONFIG_UNSAFE")
    config.check()
    _authorize(resolve, session, "read")
    require(type(origin) is Origin, "SOURCE_REFERENCE")
    origin.bind()
    require(type(ref) is str and origin.attempt.ref == ref, "SOURCE_REFERENCE")
    with _transaction(Path(directory).absolute(), "ro") as db:
        journal, revision, tip = _load(db, origin, retained)
    require(journal.outcome is not None, "SOURCE_UNDECIDED")
    return Committed(Checkpoint(revision, tip), journal.outcome, journal.events, journal.records)
