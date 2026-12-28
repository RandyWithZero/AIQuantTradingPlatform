"""ASGI-only, one empty A ledger per node. No callbacks or order fixtures."""

import asyncio
from dataclasses import replace
from uuid import UUID

import pytest
from httpx import ASGITransport, AsyncClient

from backend.core.api import Session, create_app
from backend.core.contracts import SCOPE, SOURCE
from backend.core.ledger import EmptyRead, HistoryError, Ledger


def _book(binding, **overrides):
    args = dict(intent=None, decision=None, accepted=None, cash={"USD": "1000.00"},
                live_enabled=False, allow_options=False, empty=binding)
    return Ledger(**(args | overrides))


async def _get(book, viewer, target, resolved, access):
    def resolve(token):
        assert token == "synthetic-reader"
        resolved.append(viewer)
        return viewer

    app = create_app(book, resolve=resolve, record_access=access.append)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local", trust_env=False) as client:
        return await client.get(f"/v1/SIMULATOR/accounts/{target}",
                                headers={"Authorization": "Bearer synthetic-reader"})


def test_s19_denies_b_before_ledger_read():
    binding = EmptyRead("synthetic", "s19", "101", SCOPE)
    book = _book(binding)
    viewer = Session(SCOPE, "VIEWER", frozenset({"account:read"}))
    resolved, access = [], []
    assert book.empty_read_attempts(binding) == 0
    response = asyncio.run(_get(book, viewer, "B", resolved, access))
    assert book.empty_read_attempts(binding) == 0
    assert len(resolved) == 1 and resolved[0] is viewer
    assert response.status_code == 403 and response.content == b'{"detail":"FORBIDDEN"}'
    assert sorted(response.headers.multi_items()) == [
        ("cache-control", "no-store"), ("content-length", str(len(response.content))),
        ("content-type", "application/json")]
    entry, = access
    assert str(UUID(entry["request_id"])) == entry["request_id"] and entry["time"].endswith("Z")
    assert entry == dict(action="account:read", result="FORBIDDEN", role=None, scope=None,
                         request_id=entry["request_id"], time=entry["time"])


def test_s19_authorized_a_reaches_empty_ledger_but_holds():
    binding = EmptyRead("synthetic", "control", "102", SCOPE)
    book = _book(binding)
    viewer = Session(SCOPE, "VIEWER", frozenset({"account:read"}))
    resolved, access = [], []
    response = asyncio.run(_get(book, viewer, "A", resolved, access))
    assert book.empty_read_attempts(binding) == 1
    assert response.status_code == 503 and response.json() == {"detail": "HOLD"}
    assert response.headers["cache-control"] == "no-store"
    entry, = access
    assert (entry["result"], entry["role"], entry["scope"]) == ("AUTHORIZED", "VIEWER", SCOPE)


def test_s19_read_binding_cannot_be_reused_for_intake_or_another_run():
    binding = EmptyRead("synthetic", "s19", "103", SCOPE)
    book = _book(binding)
    for change in (dict(database="other"), dict(schema="other"), dict(t1_xid="104")):
        with pytest.raises(HistoryError, match="EMPTY_READ_MISMATCH"):
            book.empty_read_attempts(replace(binding, **change))
    for change in (dict(scope=("SIMULATOR", "B")), dict(scope=("LIVE", "A")),
                   dict(schema=""), dict(t1_xid=True), dict(t1_xid="0")):
        with pytest.raises(ValueError, match="INVALID_EMPTY_READ"):
            replace(binding, **change)
    for change in (dict(intent=b"{}"), dict(cash={"USD": "999.99"})):
        with pytest.raises(ValueError, match="INVALID_EMPTY_LEDGER"):
            _book(binding, **change)
    for flag in ("live_enabled", "allow_options"):
        with pytest.raises(ValueError, match="CONFIG_UNSAFE"):
            _book(binding, **{flag: True})
    with pytest.raises(HistoryError, match="NO_BOUND_ORDER"):
        book.consume(b"{}", source=SOURCE, callback_id="unregistered")
    with pytest.raises(HistoryError, match="NO_UNIQUE_QUARANTINE"):
        book.quarantine_audit(pin=(), call_id="unregistered")
    for read in (book.audit, book.recover):
        with pytest.raises(HistoryError, match="NO_BOUND_ORDER"):
            read()
    assert book.empty_read_attempts(binding) == 0
