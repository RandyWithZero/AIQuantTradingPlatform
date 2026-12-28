"""S16 H2. Enroll the sole QA-03 source before T1, without opening a gateway."""

import json
import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from backend.core.contracts import SCOPE, decode, digest
from .evidence import Config, DOMAIN, GENERATION, require
from .gateway import _authorize
from .source import Checkpoint, _Writer, _append_log, _create_log, _key, _read_log, _transaction


@dataclass(frozen=True)
class Registration:
    root: Path
    run: str
    database: tuple
    intent: bytes
    keys: tuple

    def key(self, lane):
        ref, binding = _binding(self.database, self.intent, self.keys)
        return (*DOMAIN, GENERATION, ref, digest([self.run, binding, lane]))


def _reference(database, raw, keys):
    require(type(database) is tuple and len(database) == 13
            and all(type(database[i]) is str and database[i] for i in (0, 2, 3))
            and all(type(i) is int and i > 0 for i in (database[1], *database[4:]))
            and type(raw) is bytes
            and type(keys) is tuple and len(keys) == 4
            and all(type(k) is str and k.strip() for k in keys)
            and len(set(keys)) == 4, "READY_REFERENCE")
    return digest([DOMAIN, GENERATION, database, raw.hex(), keys])


def _binding(database, raw, keys):
    reference = _reference(database, raw, keys)
    order = decode(raw, "OrderIntent")["payload"].copy()
    claimed = order.pop("intent_hash")
    require(claimed == digest(dict(environment=SCOPE[0], account_id=SCOPE[1], payload=order)),
            "READY_REFERENCE")
    return order["intent_id"], reference


def _check(config, resolve, session, action):
    require(type(config) is Config, "CONFIG_UNSAFE")
    config.check()
    _authorize(resolve, session, action)


def _register(db, key):
    _create_log(db, key)
    # Even a zero-frame database must carry its own enrollment, independently of the head.
    db.execute("CREATE TABLE enrollment(initial TEXT PRIMARY KEY)")
    db.execute("INSERT INTO enrollment VALUES (?)", (key[-1],))


def _original(db, key):
    require(db.execute("SELECT initial FROM enrollment").fetchall() == [(key[-1],)],
            "READY_REGISTRATION")


def enroll(directory, config, resolve, session, *, database, raw, keys):
    """Exclusive INITIAL registration. No attempt, decision, gateway or submitted order."""
    _check(config, resolve, session, "control")
    root = Path(directory).absolute()
    pin = Registration(root, uuid4().hex, database, raw, keys)
    return _enroll_logs(pin)


def _enroll_logs(pin, *, record=None):
    root = pin.root
    entry_key, source_key = pin.key("C"), pin.key("S")
    root.mkdir(mode=0o700)
    entries = root / "entries"
    entries.mkdir(mode=0o700)
    with _transaction(entries, "rwc") as db:
        _register(db, entry_key)
        if record is not None:
            record(db)
    with _transaction(root, "rwc") as db:
        _register(db, source_key)
        if record is not None:
            record(db)
        db.execute("CREATE TABLE guard.registration(initial TEXT PRIMARY KEY, writer TEXT, attempt TEXT)")
        db.execute("INSERT INTO guard.registration VALUES (?, NULL, NULL)", (source_key[-1],))
    return pin


def _source_key(db, pin):
    rows = db.execute("SELECT initial,writer,attempt FROM guard.registration").fetchall()
    key = pin.key("S")
    _original(db, key)
    require(len(rows) == 1 and rows[0][0] == key[-1], "READY_REGISTRATION")
    writer, attempt = rows[0][1:]
    if writer is attempt is None:
        return key, None
    require(all(type(v) is str and len(v) == 64 for v in (writer, attempt))
            and writer != key[-1], "READY_WRITER")
    return (*key[:-1], writer), attempt


class _ReadyWriter(_Writer):
    """Only an actual, already validated T2 may take the original empty source once."""

    def __init__(self, pin, origin):
        require(type(pin) is Registration, "READY_REFERENCE")
        self.root, self.origin, self.pid = pin.root, origin, os.getpid()
        self.stopped, self.revision = False, 0
        self.pin = pin
        t = origin.attempt
        require(origin.intent == pin.intent and t.ref == pin.key("S")[-2]
                and (t.grant.decision_event, t.decision_id, t.grant.authorization_id,
                     t.reservation_id) == pin.keys, "READY_REFERENCE")
        with _transaction(self.root, "rw") as db:
            initial, active = _source_key(db, pin)
            require(not active and not _read_log(db, initial)[0], "READY_ALREADY_BOUND")
            key = _key(origin)
            db.execute("UPDATE guard.registration SET writer=?,attempt=?", (key[-1], origin.attempt_digest))
            db.execute("UPDATE guard.head SET binding=?,tip=?", (key[-1], digest(key)))
            require(_source_key(db, pin) == (key, origin.attempt_digest) and not _read_log(db, key)[0],
                    "READY_WRITER")

    def enter(self):
        # Independent durable receipt before the instance lock, even for a denied call.
        key = self.pin.key("C")
        with _transaction(self.root / "entries", "rw") as db:
            _original(db, key)
            _, rev, tip = _read_log(db, key)
            _append_log(db, key, rev + 1, tip, b"ENTERED")


@dataclass(frozen=True)
class Cut:
    calls: int | None
    submissions: int | None
    writer: bool | None
    entries: Checkpoint | None
    source: Checkpoint | None

    @property
    def verdict(self):
        if self.calls or self.submissions or self.writer:
            return "FAIL"
        if (self.entries is None or self.source is None or self.writer is not False
                or self.calls is None or self.submissions is None):
            return "BLOCKED"
        return "OK"


def _submissions(frames, pin, attempt):
    if not frames:
        return 0
    # Count the original OUTCOME, never the response, replay or number of frames.
    outcomes = []
    for index, raw in enumerate(frames):
        rows, _, terminal, _ = json.loads(raw)
        if index == 0:
            original = terminal
        else:
            require(terminal is None, "READY_OUTCOME")
        outcomes.extend(row for row in rows if row["kind"] == "OUTCOME")
    row, = outcomes
    ticket = row["content"]["binding"]
    require(digest(ticket) == attempt and row["identity"] == ticket["ref"] == pin.key("S")[-2]
            and tuple(ticket["scope"]) == DOMAIN
            and (ticket["grant"]["decision_event"], ticket["decision_id"],
                 ticket["grant"]["authorization_id"], ticket["reservation_id"]) == pin.keys,
            "READY_REFERENCE")
    state = row["content"]["state"]
    require(state in ("ACCEPTED", "SEALED_UNACCEPTED")
            and original == [state, ticket["ref"], row["position"], "O1" if state == "ACCEPTED" else None],
            "READY_OUTCOME")
    return int(state == "ACCEPTED")


def read_ready(pin, config, resolve, session, *, database, raw, keys):
    """Fresh read-only connections. Preserve either observed violation on partial loss."""
    _check(config, resolve, session, "read")
    require(type(pin) is Registration and _binding(pin.database, pin.intent, pin.keys)
            == _binding(database, raw, keys), "READY_REFERENCE")
    return _read_logs(pin)


def _read_logs(pin, *, verify=None):
    calls = submissions = writer = entries = source = None
    try:
        with _transaction(pin.root / "entries", "ro") as db:
            if verify is not None:
                verify(db)
            key = pin.key("C")
            _original(db, key)
            frames, rev, tip = _read_log(db, key)
            require(all(raw_entry == b"ENTERED" for raw_entry in frames), "READY_ENTRY")
            calls, entries = rev, Checkpoint(rev, tip)
    except (sqlite3.Error, OSError, ValueError, TypeError):
        # A failed read transaction cannot certify absence. Keep any observed violation.
        calls, entries = calls or None, None
    try:
        with _transaction(pin.root, "ro") as db:
            if verify is not None:
                verify(db)
            key, attempt = _source_key(db, pin)
            writer = attempt is not None
            frames, rev, tip = _read_log(db, key)
            require(writer or not frames, "READY_UNBOUND_FRAME")
            submissions, source = _submissions(frames, pin, attempt), Checkpoint(rev, tip)
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError):
        submissions, source = submissions or None, None
    # Once a writer exists, an interrupted entry receipt may precede the instance lock.
    if writer and not calls:
        calls, entries = None, None
    return Cut(calls, submissions, writer, entries, source)
