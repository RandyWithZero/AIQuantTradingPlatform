"""Synthetic binding storage with an exclusive temporary directory, no desktop server."""
import json
import multiprocessing
from unittest.mock import patch

import pytest

from backend.personal import binding_settings as storage
from backend.personal.broker_binding import SyntheticAuthorization
from test_broker_binding import CONFIG, SOURCES, checked, choose


def _save(path, source):
    settings = storage.BindingSettings(path, CONFIG)
    checked(settings.verified().status(), "UNBOUND")
    request = choose(settings.verified(), source)
    assert not path.exists()
    result = checked(settings.verified().apply(request), "SIMULATED")
    assert result["saved"] is True and result["source"] == source
    assert result["option_id"] == request["option_id"]
    assert settings.verified().status() == result
    with pytest.raises(ValueError, match="STALE_FLOW"):
        settings.verified().apply(request)


def _restore_and_unlink(path, source):
    before = path.read_bytes()
    settings = storage.BindingSettings(path, CONFIG)
    bound = checked(settings.verified().status(), "SIMULATED")
    assert bound["saved"] is True and bound["source"] == source
    assert bound["option_id"] == source + "-DEMO-2" and path.read_bytes() == before
    request = dict(action="unlink", source=source, binding_id=bound["binding_id"])
    empty = checked(settings.verified().apply(request), "UNBOUND")
    assert empty["saved"] is False and not path.exists()


def _check_empty(path):
    state = checked(storage.BindingSettings(path, CONFIG).verified().status(), "UNBOUND")
    assert state["saved"] is False and not path.exists()


def _fresh(target, *args):
    # Never fork the previous binding object or transfer a pending authorization.
    process = multiprocessing.get_context("spawn").Process(target=target, args=args)
    process.start()
    try:
        process.join(10)
        assert process.exitcode == 0, target.__name__
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        process.close()


@pytest.mark.parametrize("source", SOURCES)
def test_cross_process_binding_and_removal(tmp_path, source):
    path = tmp_path / "choice.json"
    _fresh(_save, path, source)
    assert list(tmp_path.iterdir()) == [path]
    assert path.stat().st_mode & 0o777 == 0o600
    assert json.loads(path.read_bytes()) == dict(version=1, source=source, option_id=source + "-DEMO-2")
    _fresh(_restore_and_unlink, path, source)
    assert not list(tmp_path.iterdir())
    _fresh(_check_empty, path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("source", SOURCES)
def test_refusals_never_save_or_remove(tmp_path, source, capsys, caplog):
    path = tmp_path / "choice.json"
    settings = storage.BindingSettings(path, CONFIG)
    empty = checked(settings.verified().status(), "UNBOUND")
    authorize = dict(action="authorize", source=source)
    with patch.object(SyntheticAuthorization, "authorize", return_value=None):
        with pytest.raises(ValueError, match="AUTHORIZATION_FAILED"):
            settings.verified().apply(authorize)
    with patch.object(SyntheticAuthorization, "authorize", side_effect=RuntimeError("SYNTHETIC-FAULT")):
        with pytest.raises(ValueError, match="BINDING_UNAVAILABLE"):
            settings.verified().apply(authorize)
    confirm = choose(settings.verified(), source)
    with patch.object(SyntheticAuthorization, "confirm", return_value=False):
        with pytest.raises(ValueError, match="CONFIRM_FAILED"):
            settings.verified().apply(confirm)
        with pytest.raises(ValueError, match="STALE_FLOW"):
            settings.verified().apply(confirm)
    assert settings.verified().status() == empty and not path.exists()
    request = choose(settings.verified(), source)
    bound = checked(settings.verified().apply(request), "SIMULATED")
    original = path.read_bytes()
    with patch.object(SyntheticAuthorization, "unlink", return_value=False):
        with pytest.raises(ValueError, match="UNLINK_FAILED"):
            settings.verified().apply(dict(action="unlink", source=source, binding_id=bound["binding_id"]))
    assert settings.verified().status() == bound and path.read_bytes() == original
    assert not caplog.records and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("unlink", [False, True])
@pytest.mark.parametrize("fault", ["unreadable", "old"])
def test_lost_readback(tmp_path, source, unlink, fault):
    path = tmp_path / "choice.json"
    settings = storage.BindingSettings(path, CONFIG)
    command = choose(settings.verified(), source)
    if unlink:
        bound = settings.verified().apply(command)
        command = dict(action="unlink", source=source, binding_id=bound["binding_id"])
    read = storage.read_record
    previous = read(path)

    def lost(file):
        if read(file) != previous:  # Lose only the read after a real commit.
            if fault == "old":
                return previous
            raise OSError("SYNTHETIC-FAULT")
        return previous

    with patch.object(storage, "read_record", lost):
        with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
            settings.verified().apply(command)
    assert path.exists() is not unlink
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        settings.verified().status()
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        settings.verified().apply(command)
    recovered = storage.BindingSettings(path, CONFIG).verified().status()
    checked(recovered, "UNBOUND" if unlink else "SIMULATED")
    assert recovered["saved"] is not unlink


def test_invalid_record_blocks_reads_and_writes(tmp_path):
    path = tmp_path / "choice.json"
    settings = storage.BindingSettings(path, CONFIG)
    confirm = choose(settings.verified(), "IBKR")
    bad = b'{"version":true,"source":"IBKR","option_id":"IBKR-DEMO-2"}'
    path.write_bytes(bad)
    for desk in (settings, storage.BindingSettings(path, CONFIG)):
        with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
            desk.verified().status()
        with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
            desk.verified().apply(confirm)
        assert path.read_bytes() == bad


def test_uncommitted_write_and_untrusted_file(tmp_path):
    path = tmp_path / "choice.json"
    settings = storage.BindingSettings(path, CONFIG)
    request = choose(settings.verified(), "IBKR")
    with patch.object(storage.os, "replace", side_effect=PermissionError):
        with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
            settings.verified().apply(request)
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        settings.verified().status()
    other = tmp_path / "other"
    other.write_bytes(b'{"version":1,"source":"IBKR","option_id":"IBKR-DEMO-2"}')
    path.symlink_to(other)
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        storage.BindingSettings(path, CONFIG).verified()
