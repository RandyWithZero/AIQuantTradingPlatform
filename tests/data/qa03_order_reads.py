"""Explicit S19 nodes. Fresh isolated Ops database, combined Core and DATA dependencies."""

import json
import os
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
import pytest

from backend.core.api import Session
from backend.data import order_reads, outbox


TARGET = ("SIMULATOR", "B")


@pytest.fixture(scope="module")
def connect():
    if not __debug__ or os.getenv("DATA01_OPS_TEST") != "1":
        pytest.fail("requires approved isolated Ops database")
    schema = "s19_" + uuid4().hex

    def open_lab():
        return psycopg.connect(
            "host=/run/data01 port=5432 dbname=data01_test user=data01_test connect_timeout=3",
            autocommit=True, options=f"-c search_path={schema} -c timezone=UTC -c statement_timeout=8000")

    with open_lab() as db:
        db.execute(Path("db/migrations/001_simulator.up.sql").read_text())
        db.execute(f"CREATE SCHEMA {schema}")
        order_reads.initialize(db)
    return open_lab


@pytest.fixture
def viewer():
    return Session(outbox.SCOPE, "VIEWER", frozenset({"account:read"}))


@pytest.fixture
def original(binding):
    return json.dumps(binding[0], sort_keys=True, separators=(",", ":")).encode()


def denied(method, db, viewer, pair, *args):
    with pytest.raises(ValueError) as caught:
        method(db, TARGET, *args, viewer=viewer, audit=pair)
    error = caught.value
    assert type(error) is ValueError and error.args == ("FORBIDDEN",)
    assert not vars(error) and error.__context__ is error.__cause__ is None


def test_original_denials(connect, viewer, original):
    with connect() as db, order_reads.denials(db, viewer, original) as pair:
        denied(outbox.pending, db, viewer, pair)
        first, = pair.request_ids
        denied(outbox.replay, db, viewer, pair, json.loads(original))
        ids = pair.request_ids
        assert ids[0] == first != ids[1] and all(type(i) is UUID for i in ids)
        with connect() as before, pytest.raises(RuntimeError, match="ORDER_READ_EVIDENCE"):
            pair.verify(before)
    with connect() as reader:
        assert pair.verify(reader) == ids
        rows = reader.execute("""
            SELECT viewer_ref, datid, pid, backend_start, xid, ordinal, action, intent_hash, request_id
            FROM qa03_order_read_audit WHERE environment=%s AND account_id=%s AND viewer_ref=%s
            ORDER BY ordinal
        """, (*outbox.SCOPE, pair.viewer_ref)).fetchall()
        assert rows == [
            (pair.viewer_ref, *pair.origin, 1, "pending", None, first),
            (pair.viewer_ref, *pair.origin, 2, "replay", sha256(original).hexdigest(), ids[1]),
        ]
        assert outbox.pending(reader, outbox.SCOPE) == []


def test_reuse_in_later_transaction_fails(connect, viewer, original):
    with connect() as db:
        with order_reads.denials(db, viewer, original) as pair:
            denied(outbox.pending, db, viewer, pair)
            denied(outbox.replay, db, viewer, pair, json.loads(original))
        with db.transaction(), pytest.raises(RuntimeError, match="ORDER_READ_BINDING"):
            outbox.pending(db, TARGET, viewer=viewer, audit=pair)
        with pytest.raises(RuntimeError, match="ORDER_READ_EVIDENCE"):
            pair.verify(db)
        with connect() as reader:
            assert pair.verify(reader) == pair.request_ids


@pytest.mark.parametrize("case,reason", [
    ("same_fields_new_session", "BINDING"),
    ("different_connection", "BINDING"),
    ("changed_intent", "INTENT"),
    ("duplicate_pending", "SEQUENCE"),
    ("missing_replay", "INCOMPLETE"),
    ("abort_after_both", "ABORT"),
])
def test_incomplete_or_misbound_rolls_back(connect, viewer, original, case, reason):
    with connect() as db, connect() as other:
        with pytest.raises(RuntimeError, match=f"^ORDER_READ_{reason}$"):
            with order_reads.denials(db, viewer, original) as pair:
                denied(outbox.pending, db, viewer, pair)
                if case == "duplicate_pending":
                    outbox.pending(db, TARGET, viewer=viewer, audit=pair)
                elif case != "missing_replay":
                    actor = replace(viewer) if case == "same_fields_new_session" else viewer
                    conn = other if case == "different_connection" else db
                    intent = {} if case == "changed_intent" else json.loads(original)
                    if case == "abort_after_both":
                        denied(outbox.replay, db, viewer, pair, intent)
                        raise RuntimeError("ORDER_READ_ABORT")
                    outbox.replay(conn, TARGET, intent, viewer=actor, audit=pair)
        assert len(pair.request_ids) == (2 if case == "abort_after_both" else 1)
        assert other.execute("SELECT pg_xact_status(%s::xid8)", (pair.origin[3],)).fetchone() == ("aborted",)
        assert not other.execute("SELECT 1 FROM qa03_order_read_audit WHERE viewer_ref=%s",
                                 (pair.viewer_ref,)).fetchall()
        with pytest.raises(RuntimeError, match="ORDER_READ_EVIDENCE"):
            pair.verify(other)


def test_invalid_context_never_enters_reads(connect, viewer, original):
    with connect() as db:
        for bad in (None, replace(viewer, scope=TARGET), replace(viewer, role="AUDITOR"),
                    replace(viewer, permissions=frozenset())):
            with pytest.raises(RuntimeError, match="ORDER_READ_VIEWER"):
                with order_reads.denials(db, bad, original):
                    pytest.fail("unbound viewer")
        with db.transaction(), pytest.raises(RuntimeError, match="ORDER_READ_OUTER_TRANSACTION"):
            with order_reads.denials(db, viewer, original):
                pytest.fail("nested pair")
        with pytest.raises(RuntimeError, match="ORDER_READ_BINDING"):
            outbox.pending(db, TARGET, viewer=viewer)
        with pytest.raises(ValueError, match="^FORBIDDEN$"):
            outbox.pending(db, TARGET)
