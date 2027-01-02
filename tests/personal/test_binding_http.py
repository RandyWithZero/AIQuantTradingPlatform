"""Local-only ADR 0007. Never record a live flow or binding identifier."""

import json
import sqlite3
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from http.server import HTTPServer
from os.path import samestat
from unittest.mock import patch

import pytest

from backend.personal import binding_settings as storage
from backend.personal.__main__ import AUTHORITY, HOST, ORIGIN, Desk
from backend.personal.broker_binding import SyntheticAuthorization
from personal_evidence import data_version
from test_broker_binding import CONFIG, SOURCES, checked
from test_http import durable, exchange, service, wait_for_fill_or_stop
from test_strategy_replay_http import originals


URL = "/api/broker-binding"
UNKNOWN = {"error": "BINDING_UNCONFIRMED"}


def call(command=None, expected=200):
    return exchange(command, path=URL, expected=expected)


def select(send, source):
    choices = checked(send(dict(action="authorize", source=source)), "CHOOSING")
    assert choices["saved"] is False
    option = choices["choices"][1]
    assert option["option_id"] == source + "-DEMO-2"
    request = dict(action="select", source=source, flow_id=choices["flow_id"], option_id=option["option_id"])
    selected = checked(send(request), "CONFIRMING")
    assert selected["flow_id"] != request["flow_id"] and selected["saved"] is False
    assert selected["label"] == option["label"] and selected["option_id"] == option["option_id"]
    return dict(request, action="confirm", flow_id=selected["flow_id"])


@contextmanager
def unchanged(path):
    before = exchange()
    assert before["status"] == "PAUSED" and before["environment"] == "SIMULATOR"
    assert before["account_id"] == "A" and before["live_enabled"] is before["allow_options"] is False
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
        rows, version = originals(reader), data_version(reader)
        yield
        assert exchange() == before and originals(reader) == rows and data_version(reader) == version


@pytest.mark.parametrize("source,route,qty", [("IBKR", "US-S", 10), ("TIGER", "HK-S", 200)])
def test_binding_restart(tmp_path, source, route, qty):
    db = tmp_path / "desk.sqlite3"
    file = tmp_path / "desk.sqlite3.binding.json"
    with service(db, "new"):
        identity = db.stat()
        with unchanged(db):
            empty = checked(call(), "UNBOUND")
            confirm = select(call, source)
            assert not file.exists()
            bound = checked(call(confirm), "SIMULATED")
            assert bound["saved"] is True and bound == call()
            record = dict(version=1, source=source, option_id=confirm["option_id"])
            assert json.loads(file.read_bytes()) == record and file.stat().st_mode & 0o777 == 0o600
            assert bound["option_id"] == record["option_id"] and bound["source"] == source
            assert call(confirm, 409) == {"error": "STALE_FLOW"}
            assert call() == bound

        # Separate stock control window, after saving. Prove the actual source.
        base = exchange()["config"]
        cfg = dict(base, route=route, qty=qty)
        assert exchange(dict(action="configure", base_config=base, config=cfg))["config"] == cfg
        assert exchange(dict(action="start", config=cfg))["status"] == "RUNNING"
        held = wait_for_fill_or_stop("PAUSE")
        evidence = durable(db, held)
        order, = evidence[0]
        assert order["issued"]["source"]["name"] == "LOCAL_SIM" and order["route"] == route
        assert call() == bound

    with service(db, "existing"), unchanged(db):
        assert samestat(identity, db.stat()) and durable(db, exchange()) == evidence
        restored = checked(call(), "SIMULATED")
        assert restored["binding_id"] != bound["binding_id"]
        assert restored == dict(bound, binding_id=restored["binding_id"])
        old = dict(action="unlink", source=source, binding_id=bound["binding_id"])
        assert call(old, 409) == {"error": "STALE_BINDING"}
        assert call() == restored and json.loads(file.read_bytes()) == record
        assert call(dict(old, binding_id=restored["binding_id"])) == empty
        assert call() == empty and not file.exists()

    with service(db, "existing"), unchanged(db):
        assert samestat(identity, db.stat()) and durable(db, exchange()) == evidence
        assert call() == empty and empty["saved"] is False and not file.exists()


def test_pending_and_saved_are_per_desk(tmp_path):
    one, two = tmp_path / "one.db", tmp_path / "two.db"
    with service(one, "new"):
        confirm = select(call, "IBKR")
    with service(one, "existing"):
        checked(call(), "UNBOUND")
        assert call(confirm, 409) == {"error": "STALE_FLOW"}
        checked(call(select(call, "IBKR")), "SIMULATED")
    with service(two, "new"):
        checked(call(), "UNBOUND")
        checked(call(select(call, "TIGER")), "SIMULATED")
    with service(one, "existing"):
        assert checked(call(), "SIMULATED")["source"] == "IBKR"


@pytest.fixture
def local(tmp_path):
    # Same HTTP handler, with no engine or trading connection attached.
    file = tmp_path / "local.db.binding.json"
    with HTTPServer((HOST, 0), Desk) as server:
        server.settings = storage.BindingSettings(file, CONFIG)
        server.timeout = 3

        def request(command=None, expected=200, *, raw=None, url=URL, headers=None):
            fields = {"Host": AUTHORITY, "Origin": ORIGIN, "Content-Type": "application/json"}
            fields.update(headers or {})
            if command is not None:
                raw = json.dumps(command)
            with closing(HTTPConnection(*server.server_address, timeout=3)) as client:
                client.request("GET" if raw is None else "POST", url, raw, fields)
                server.handle_request()
                response = client.getresponse()
                assert response.status == expected and response.getheader("Cache-Control") == "no-store"
                return json.loads(response.read())

        yield request, file


@pytest.mark.parametrize("source", SOURCES)
def test_auth_failures(local, source, capsys, caplog):
    send, file = local
    empty = checked(send(), "UNBOUND")
    authorize = dict(action="authorize", source=source)
    with patch.object(SyntheticAuthorization, "authorize", return_value=None):
        assert send(authorize, 503) == {"error": "AUTHORIZATION_FAILED"}
    with patch.object(SyntheticAuthorization, "authorize", side_effect=RuntimeError("SYNTHETIC-FAULT")):
        assert send(authorize, 503) == {"error": "BINDING_UNAVAILABLE"}
    with patch.object(SyntheticAuthorization, "confirm", return_value=False):
        confirm = select(send, source)
        assert send(confirm, 503) == {"error": "CONFIRM_FAILED"}
        assert send(confirm, 409) == {"error": "STALE_FLOW"}
    assert send() == empty and not file.exists()
    bound = checked(send(select(send, source)), "SIMULATED")
    original = file.read_bytes()
    with patch.object(SyntheticAuthorization, "unlink", return_value=False):
        unlink = dict(action="unlink", source=source, binding_id=bound["binding_id"])
        assert send(unlink, 503) == {"error": "UNLINK_FAILED"}
    assert send() == bound and file.read_bytes() == original
    assert not caplog.records and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("unlink", [False, True])
@pytest.mark.parametrize("fault", ["unreadable", "old"])
def test_lost_readback(local, source, unlink, fault):
    send, file = local
    command = select(send, source)
    if unlink:
        bound = send(command)
        command = dict(action="unlink", source=source, binding_id=bound["binding_id"])
    previous = storage.read_record(file)
    read = storage.read_record

    def lost(path):
        if read(path) != previous:  # Only lose evidence after the real commit.
            if fault == "old":
                return previous
            raise OSError("SYNTHETIC-FAULT")
        return previous

    with patch.object(storage, "read_record", lost):
        assert send(command, 503) == UNKNOWN
    assert file.exists() is not unlink
    assert send(expected=503) == UNKNOWN and send(command, 503) == UNKNOWN
    recovered = storage.BindingSettings(file, CONFIG).verified().status()
    checked(recovered, "UNBOUND" if unlink else "SIMULATED")
    assert recovered["saved"] is not unlink


def test_uncommitted_write_and_untrusted_file(local, tmp_path):
    send, file = local
    confirm = select(send, "IBKR")
    with patch.object(storage.os, "replace", side_effect=PermissionError):
        assert send(confirm, 503) == UNKNOWN
    assert not list(tmp_path.iterdir()) and send(expected=503) == UNKNOWN
    other = tmp_path / "other"
    other.write_bytes(b'{"version":1,"source":"IBKR","option_id":"IBKR-DEMO-2"}')
    file.symlink_to(other)
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        storage.BindingSettings(file, CONFIG).verified()


def test_corrupt_record_cannot_be_replaced(tmp_path):
    db = tmp_path / "desk.db"
    file = storage.settings_path(db)
    bad = b'{"version":true,"source":"IBKR","option_id":"IBKR-DEMO-1"}'
    with service(db, "new"), unchanged(db):
        call(select(call, "IBKR"))
        file.write_bytes(bad)
        assert call(expected=503) == UNKNOWN
    with service(db, "existing"), unchanged(db):
        assert call(expected=503) == UNKNOWN
        assert call(dict(action="authorize", source="IBKR"), 503) == UNKNOWN
        assert file.read_bytes() == bad


def test_no_client_overrides(local, capsys, caplog):
    send, file = local
    authorize = dict(action="authorize", source="IBKR")
    for header in ({"Origin": "null"}, {"Host": "localhost"}, {"Sec-Fetch-Site": "cross-site"},
                   {"Authorization": "SYNTHETIC"}, {"Cookie": "SYNTHETIC"}):
        assert send(authorize, 403, headers=header) == {}
        assert send(expected=403, headers=header) == {}
    assert send(authorize, 404, url=URL + "?source=TIGER") == {}
    assert send(authorize, 400, headers={"Content-Type": "text/plain"}) == {}
    for raw in ('{"action":"authorize","source":"TIGER","source":"IBKR"}', "[]", "null", "{"):
        assert send(raw=raw, expected=400) == {"error": "INVALID_BINDING"}
    confirm = select(send, "IBKR")
    for field in ("account_id", "credentials", "grant", "adapter", "live_enabled", "allow_options",
                  "binding_id", "trading_enabled", "route", "persist", "clock", "saved", "connected"):
        assert send(dict(confirm, **{field: "SYNTHETIC"}), 400) == {"error": "INVALID_BINDING"}
    assert send(dict(confirm, option_id="OTHER"), 400) == {"error": "INVALID_OPTION"}
    assert send(dict(confirm, source="TIGER"), 409) == {"error": "STALE_FLOW"}
    assert not file.exists() and checked(send(), "CONFIRMING")["saved"] is False
    checked(send(dict(action="cancel", source="IBKR", flow_id=confirm["flow_id"])), "UNBOUND")
    assert not caplog.records and capsys.readouterr() == ("", "")
