"""Independent SQLite cursors for Vega's original, non-executable event pages."""

import sqlite3
from contextlib import closing
from pathlib import Path

from backend.options.lifecycle.index import PageRejected, read_index, verify_pages


ROUTES = ("US-C", "US-P", "HK-C", "HK-P")


def create(path, context):
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE originals(
            route TEXT PRIMARY KEY, cursor INTEGER NOT NULL, positions BLOB NOT NULL,
            history BLOB NOT NULL, evidence BLOB NOT NULL)""")
        db.execute("""CREATE TABLE pages(
            route TEXT NOT NULL, ordinal INTEGER NOT NULL, raw BLOB NOT NULL,
            PRIMARY KEY(route, ordinal), UNIQUE(route, raw))""")
        db.execute("""CREATE TABLE quarantine(
            route TEXT NOT NULL, cursor INTEGER NOT NULL, raw BLOB NOT NULL, reason TEXT NOT NULL)""")
        for route in ROUTES:
            index = read_index(route=route, context=context)
            db.execute("INSERT INTO originals VALUES (?,0,?,?,?)",
                       (route, index.positions_raw, index.history_raw, index.index_raw))


def _open(path, mode):
    return closing(sqlite3.connect(Path(path).resolve().as_uri() + "?mode=" + mode, uri=True))


def _prefix(db, route, index):
    head = db.execute("SELECT cursor, positions, history, evidence FROM originals WHERE route=?",
                      (route,)).fetchone()
    rows = db.execute("SELECT ordinal, raw FROM pages WHERE route=? ORDER BY ordinal",
                      (route,)).fetchall()
    if (head != (len(rows), index.positions_raw, index.history_raw, index.index_raw)
            or rows != list(enumerate(index.pages[:len(rows)], 1))):
        raise ValueError("HISTORY_DAMAGED")
    return tuple(raw for _, raw in rows)


def restore(path, route, context):
    """Return only committed originals within the independently verified prefix."""
    index = read_index(route=route, context=context)
    with _open(path, "ro") as db:
        db.execute("BEGIN")
        return _prefix(db, route, index)


def append(path, route, context, raw):
    if type(raw) is not bytes:
        raise ValueError("BYTES_REQUIRED")
    index = read_index(route=route, context=context)
    with _open(path, "rw") as db, db:
        db.execute("BEGIN IMMEDIATE")
        prefix = _prefix(db, route, index)
        if raw in prefix:
            return "DUPLICATE"
        cursor = len(prefix)
        if cursor >= len(index.pages) or raw != index.pages[cursor]:
            try:
                verify_pages((*prefix, raw), route=route, context=context)
            except PageRejected as exc:
                db.execute("INSERT INTO quarantine VALUES (?,?,?,?)", (route, cursor, raw, str(exc)))
                return str(exc)
            raise ValueError("SOURCE_CHANGED")
        db.execute("INSERT INTO pages VALUES (?,?,?)", (route, cursor + 1, raw))
        db.execute("UPDATE originals SET cursor=cursor+1 WHERE route=?", (route,))
        return "APPENDED"
