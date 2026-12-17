"""Read-only synthetic history source and separate offline SQLite replay log."""

import json
import sqlite3
from contextlib import closing
from hashlib import sha256
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]
_EVENTS = "386bb0cea773a2dfef151b01cb5268a7e37a55dfba4f5d893a80ea337cc27c61"
_EXAMPLES = "d6de535379851f91e137b85a45defbdf90a58eca6ec0242db68a5ba8730c6b95"


def _load(path, fingerprint):
    raw = (_ROOT / path).read_bytes()
    if sha256(raw).hexdigest() != fingerprint:
        raise ValueError("SOURCE_CHANGED")
    return json.loads(raw)


def samples(route):
    """Only exact bytes from this static plan can advance this history."""
    if route not in ("US-P", "HK-P"):
        raise ValueError("UNKNOWN_HISTORY")
    source = _load("contracts/market-v2/examples.json", _EXAMPLES)[route]
    events = _load("fixtures/synthetic/oms/history.json", _EVENTS)[route]
    binding = source["binding"]
    return tuple(json.dumps(dict(
        format="offline-history-1", route=route, trace=source["trace_id"], binding=binding,
        seq=seq, event_id=f"{route}-E{seq}", alias=f"{route}-M{seq}", kind=kind,
        at=at, contracts=qty,
    ), sort_keys=True, separators=(",", ":")).encode()
        for seq, (kind, at, qty) in enumerate(events, 1))


def create(path, route):
    samples(route)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("CREATE TABLE history(route TEXT NOT NULL, cursor INTEGER NOT NULL)")
        db.execute("INSERT INTO history VALUES (?,0)", (route,))
        db.execute("CREATE TABLE events(seq INTEGER PRIMARY KEY, raw BLOB NOT NULL UNIQUE)")
        db.execute("CREATE TABLE quarantine(raw BLOB NOT NULL, reason TEXT NOT NULL)")


def _prefix(db, route, plan):
    rows = db.execute("SELECT seq, raw FROM events ORDER BY seq").fetchall()
    head = db.execute("SELECT route, cursor FROM history").fetchall()
    if head != [(route, len(rows))] or rows != list(enumerate(plan[:len(rows)], 1)):
        raise ValueError("HISTORY_DAMAGED")
    return len(rows)


def restore(path, route):
    plan = samples(route)
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("BEGIN")
        return plan[:_prefix(db, route, plan)]


def replay(path, route, raw):
    plan = samples(route)
    if type(raw) is not bytes:
        raise ValueError("BYTES_REQUIRED")
    with closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        count = _prefix(db, route, plan)
        if raw in plan[:count]:
            return "DUPLICATE"
        if count == len(plan) or raw != plan[count]:
            reason = "GAP" if raw in plan else "UNBOUND_EVENT"
            db.execute("INSERT INTO quarantine VALUES (?,?)", (raw, reason))
            return reason
        db.execute("INSERT INTO events VALUES (?,?)", (count + 1, raw))
        db.execute("UPDATE history SET cursor=cursor+1")
        return json.loads(raw)["kind"]
