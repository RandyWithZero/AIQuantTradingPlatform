"""Only local synthetic choices, including on the adapter failure paths."""
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from unittest.mock import Mock

import pytest

from backend.personal import broker, engine
from backend.personal.broker_binding import BrokerBinding, LocalGrant, SyntheticAuthorization
from backend.personal.broker_view import broker_reports
from backend.simulator.markets.evidence import Config
from personal_evidence import QUERIES, data_version


CONFIG = Config("SIMULATOR", "A", False, False, "US-S")
SOURCES = ("IBKR", "TIGER")


def checked(view, state):
    assert view["state"] == state and view["synthetic"] is True
    assert view["connected"] is view["trading_enabled"] is False
    assert view["live_enabled"] is view["allow_options"] is False
    assert view["sources"] == list(SOURCES)
    assert json.loads(json.dumps(view)) == view
    return view


def begin(desk, source):
    view = checked(desk.apply(dict(action="authorize", source=source)), "CHOOSING")
    assert view["source"] == source
    assert [v["option_id"] for v in view["choices"]] == [source + "-DEMO-1", source + "-DEMO-2"]
    return dict(action="select", source=source, flow_id=view["flow_id"],
                option_id=view["choices"][1]["option_id"])


def choose(desk, source):
    request = begin(desk, source)
    view = checked(desk.apply(request), "CONFIRMING")
    assert view["flow_id"] != request["flow_id"]
    assert view["option_id"] == request["option_id"]
    return dict(request, action="confirm", flow_id=view["flow_id"])


@pytest.mark.parametrize("source", SOURCES)
def test_server_choice_confirm_restore_and_unlink(source):
    writes = []

    def save(record):
        writes.append(record)
        return True

    desk = BrokerBinding(CONFIG, persist=save)
    request = choose(desk, source)
    assert writes == []
    bound = checked(desk.apply(request), "SIMULATED")
    assert bound["saved"] is True and bound["label"].startswith("•••• ")
    record = dict(version=1, source=source, option_id=request["option_id"])
    assert writes == [record]
    assert "flow_id" not in bound
    unlink = dict(action="unlink", source=source, binding_id=bound["binding_id"])
    for bad in (request, dict(action="authorize", source=source),
                dict(unlink, source="IBKR" if source == "TIGER" else "TIGER")):
        with pytest.raises(ValueError):
            desk.apply(bad)
        assert desk.status() == bound and writes == [record]

    reopened = BrokerBinding(CONFIG, saved=writes[0], persist=save)
    new_id = reopened.status()["binding_id"]
    assert new_id != bound["binding_id"]
    assert reopened.status() == dict(bound, binding_id=new_id)
    with pytest.raises(ValueError, match="STALE_BINDING"):
        reopened.apply(unlink)
    unbound = checked(reopened.apply(dict(unlink, binding_id=new_id)), "UNBOUND")
    assert unbound["saved"] is False and writes == [record, None]
    assert BrokerBinding(CONFIG, saved=writes[-1], persist=save).status() == unbound


@pytest.mark.parametrize("stage", [begin, choose])
def test_cancel_and_restart_invalidate_pending(stage):
    desk = BrokerBinding(CONFIG)
    request = stage(desk, "IBKR")
    cancel = dict(action="cancel", source="IBKR", flow_id=request["flow_id"])
    checked(desk.apply(cancel), "UNBOUND")
    for instance in (desk, BrokerBinding(CONFIG)):
        with pytest.raises(ValueError, match="STALE_FLOW"):
            instance.apply(request)
        checked(instance.status(), "UNBOUND")


def test_timeout_not_extended_by_selection_or_late_return():
    now = [0]
    adapter = Mock(wraps=SyntheticAuthorization("TIGER"))
    desk = BrokerBinding(CONFIG, adapters={"IBKR": SyntheticAuthorization("IBKR"), "TIGER": adapter},
                         clock=lambda: now[0])
    request = begin(desk, "TIGER")
    now[0] = 119
    selected = desk.apply(request)
    now[0] = 120
    with pytest.raises(ValueError, match="STALE_FLOW"):
        desk.apply(dict(request, action="confirm", flow_id=selected["flow_id"]))
    adapter.confirm.assert_not_called()

    def slow(grant, option):
        now[0] += 120
        return True

    adapter.confirm.side_effect = slow
    with pytest.raises(ValueError, match="CONFIRM_FAILED"):
        desk.apply(choose(desk, "TIGER"))
    checked(desk.status(), "UNBOUND")


def test_wrong_source_forged_choice_and_out_of_order():
    desk = BrokerBinding(CONFIG)
    request = begin(desk, "IBKR")
    view = desk.status()
    view["choices"].append(dict(option_id="OTHER", label="OTHER"))
    for bad in (dict(request, source="TIGER"), dict(request, option_id="TIGER-DEMO-1"),
                dict(request, option_id="OTHER"), dict(request, action="confirm")):
        with pytest.raises(ValueError):
            desk.apply(bad)
        assert len(checked(desk.status(), "CHOOSING")["choices"]) == 2
    selected = desk.apply(request)
    confirm = dict(request, action="confirm", flow_id=selected["flow_id"])
    for bad in (dict(request, action="confirm"), dict(confirm, option_id="IBKR-DEMO-1"),
                dict(confirm, source="TIGER"), dict(confirm, action="select")):
        with pytest.raises(ValueError):
            desk.apply(bad)
        assert desk.status() == selected
    assert checked(desk.apply(confirm), "SIMULATED")["saved"] is False


def test_unlink_cannot_cross_a_new_binding_to_the_same_option():
    desk = BrokerBinding(CONFIG)
    first = desk.apply(choose(desk, "TIGER"))
    old = dict(action="unlink", source="TIGER", binding_id=first["binding_id"])
    desk.apply(old)
    second = desk.apply(choose(desk, "TIGER"))
    with pytest.raises(ValueError, match="STALE_BINDING"):
        desk.apply(old)
    assert desk.status() == second


@pytest.mark.parametrize("command", [None, [], {}, dict(action="authorize", source="OTHER"),
                                     dict(action="authorize", source=["IBKR"]),
                                     dict(action="authorize", source="TIGER", option_id="TIGER-DEMO-2")])
def test_reject_unlisted_or_malformed_requests_before_authorization(command):
    provider = Mock()
    desk = BrokerBinding(CONFIG, adapters=dict.fromkeys(SOURCES, provider))
    with pytest.raises(ValueError, match="INVALID_BINDING"):
        desk.apply(command)
    assert not provider.mock_calls
    checked(desk.status(), "UNBOUND")


@pytest.mark.parametrize("field", ["account_id", "credentials", "grant", "saved", "route",
                                   "live_enabled", "allow_options", "trading_enabled"])
def test_no_client_overrides_or_echo(field, caplog, capsys):
    desk = BrokerBinding(CONFIG)
    request = choose(desk, "IBKR")
    with pytest.raises(ValueError, match="^INVALID_BINDING$"):
        desk.apply(dict(request, **{field: "UNLISTED-SAMPLE"}))
    checked(desk.status(), "CONFIRMING")
    assert not caplog.records and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("change", [dict(account_id="B"), dict(environment="OTHER"),
                                    dict(live_enabled=True), dict(allow_options=True), dict(route="HK-P")])
def test_unsafe_desk(change):
    with pytest.raises(ValueError):
        BrokerBinding(replace(CONFIG, **change))


@pytest.mark.parametrize("change", [dict(source="TIGER"), dict(option_id="OTHER"),
                                    dict(version=True), dict(connected=False), dict(grant={})])
def test_invalid_restore(change):
    record = dict(version=1, source="IBKR", option_id="IBKR-DEMO-1")
    with pytest.raises(ValueError, match="INVALID_BINDING_RECORD"):
        BrokerBinding(CONFIG, saved={**record, **change}, persist=Mock())


def test_provider_failure_and_reference_boundary(caplog, capsys):
    local = Mock()
    save = Mock(return_value=True)
    desk = BrokerBinding(CONFIG, adapters={"IBKR": local, "TIGER": SyntheticAuthorization("TIGER")},
                         persist=save)
    for bad in (None, False, LocalGrant("TIGER")):
        local.authorize.return_value = bad
        with pytest.raises(ValueError, match="AUTHORIZATION_FAILED"):
            desk.apply(dict(action="authorize", source="IBKR"))
        checked(desk.status(), "UNBOUND")

    grant = LocalGrant("IBKR")
    local.authorize.return_value = grant
    local.confirm.side_effect = [False, 1, RuntimeError("PRIVATE-SAMPLE"), True]
    for code in ("CONFIRM_FAILED", "CONFIRM_FAILED", "BINDING_UNAVAILABLE"):
        request = choose(desk, "IBKR")
        with pytest.raises(ValueError, match=f"^{code}$") as failure:
            desk.apply(request)
        assert failure.value.__context__ is None
        local.confirm.assert_called_with(grant, "IBKR-DEMO-2")
        with pytest.raises(ValueError, match="STALE_FLOW"):
            desk.apply(request)
        checked(desk.status(), "UNBOUND")
        save.assert_not_called()
    bound = checked(desk.apply(choose(desk, "IBKR")), "SIMULATED")
    local.unlink.return_value = False
    with pytest.raises(ValueError, match="UNLINK_FAILED"):
        desk.apply(dict(action="unlink", source="IBKR", binding_id=bound["binding_id"]))
    assert desk.status() == bound
    save.assert_called_once_with(dict(version=1, source="IBKR", option_id="IBKR-DEMO-2"))
    assert not caplog.records and capsys.readouterr() == ("", "")


@pytest.mark.parametrize("unlink", [False, True])
def test_unconfirmed_write_blocks_stale_view_and_retry(unlink):
    save = Mock(return_value=True)
    desk = BrokerBinding(CONFIG, persist=save)
    command = choose(desk, "TIGER")
    if unlink:
        bound = desk.apply(command)
        command = dict(action="unlink", source="TIGER", binding_id=bound["binding_id"])
    save.return_value = None
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        desk.apply(command)
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        desk.status()
    with pytest.raises(ValueError, match="BINDING_UNCONFIRMED"):
        desk.apply(command)
    assert save.call_count == 1 + int(unlink)


@pytest.mark.parametrize("source,route,qty", [("IBKR", "US-S", 10), ("TIGER", "HK-S", 200)])
def test_settings_and_reports_leave_original_book_and_route_alone(tmp_path, source, route, qty):
    path = tmp_path / "demo.db"
    with closing(engine.Engine(path, db_mode="new")) as demo:
        cfg = dict(engine.DEFAULT, route=route, qty=qty)
        demo.control(dict(action="configure", base_config=demo.state()["config"], config=cfg))
        demo.control(dict(action="start", config=cfg))
        demo.tick()
        demo.control(dict(action="pause"))
        state = demo.read_state()
        assert len(state["fills"]) == 1 and state["config"]["route"] == route
        assert state["live_enabled"] is state["allow_options"] is False

        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as reader:
            def evidence():
                return (data_version(reader), demo.db.total_changes,
                        [reader.execute(query).fetchall() for query in QUERIES.values()])

            original = evidence()
            desk = BrokerBinding(replace(CONFIG, route=route))
            reports = broker_reports()
            checked(desk.status(), "UNBOUND")
            confirm = choose(desk, source)
            with pytest.raises(ValueError, match="STALE_FLOW"):
                desk.apply(dict(confirm, flow_id="wrong"))
            bound = checked(desk.apply(confirm), "SIMULATED")
            assert desk.status() == bound and reports == broker_reports()
            assert evidence() == original and demo.read_state() == state
            checked(desk.apply(dict(action="unlink", source=source, binding_id=bound["binding_id"])),
                    "UNBOUND")
            assert evidence() == original and demo.read_state() == state
            assert engine.Simulator is broker.Simulator
