"""Server-owned synthetic settings. No engine, order transport or account database."""
from dataclasses import dataclass
from secrets import token_hex
from threading import Lock
from time import monotonic
from typing import Protocol

from backend.simulator.markets.evidence import Config, require

from .broker_reports import SOURCES


_OPTIONS = {
    "IBKR": {"IBKR-DEMO-1": "•••• 0101", "IBKR-DEMO-2": "•••• 0102"},
    "TIGER": {"TIGER-DEMO-1": "•••• 0201", "TIGER-DEMO-2": "•••• 0202"},
}
_FIELDS = {
    "authorize": {"action", "source"},
    "select": {"action", "source", "flow_id", "option_id"},
    "confirm": {"action", "source", "flow_id", "option_id"},
    "cancel": {"action", "source", "flow_id"},
    "unlink": {"action", "source", "binding_id"},
}


@dataclass(frozen=True, slots=True, eq=False, repr=False)
class LocalGrant:
    """Ephemeral authorization reference. Never serialize or accept it from a client."""
    source: str


class Authorization(Protocol):
    def authorize(self) -> LocalGrant: ...
    def confirm(self, grant: LocalGrant, option_id: str) -> bool: ...
    def unlink(self, option_id: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class SyntheticAuthorization:
    source: str

    def authorize(self):
        return LocalGrant(self.source)

    def confirm(self, grant, option_id):
        return grant.source == self.source and option_id in _OPTIONS[self.source]

    def unlink(self, option_id):
        return option_id in _OPTIONS[self.source]


def _invoke(method, *args):
    try:
        return method(*args)
    except Exception:
        pass
    # Do not chain provider details into a public error.
    raise ValueError("BINDING_UNAVAILABLE")


def _valid_option(source, option):
    return (type(source) is str and source in SOURCES
            and type(option) is str and option in _OPTIONS[source])


def validate_record(record):
    require(type(record) is dict and set(record) == {"version", "source", "option_id"}
            and type(record["version"]) is int and record["version"] == 1
            and _valid_option(record["source"], record["option_id"]), "INVALID_BINDING_RECORD")


@dataclass(frozen=True, slots=True)
class _Flow:
    grant: LocalGrant
    deadline: float
    flow_id: str
    option: str | None = None


class BrokerBinding:
    """One per local desk. Only apply() and status() are request handlers."""

    def __init__(self, config: Config, *, saved=None, persist=None,
                 adapters: dict[str, Authorization] | None = None, clock=monotonic):
        require(type(config) is Config, "CONFIG_UNSAFE")
        config.check()
        self._lock = Lock()
        self._clock = clock
        self._persist = persist
        self._adapters = ({s: SyntheticAuthorization(s) for s in SOURCES}
                          if adapters is None else dict(adapters))
        require(set(self._adapters) == set(SOURCES), "INVALID_ADAPTERS")
        self._unknown = False
        self._flow = None
        self._bound = None
        if saved is not None:
            validate_record(saved)
            require(callable(persist), "INVALID_BINDING_RECORD")
            self._bound = (saved["source"], saved["option_id"], token_hex(16))

    def _current(self):
        require(not self._unknown, "BINDING_UNCONFIRMED")
        if self._flow and self._clock() >= self._flow.deadline:
            self._flow = None
        return self._flow

    def _view(self):
        view = dict(synthetic=True, connected=False, trading_enabled=False,
                    live_enabled=False, allow_options=False, saved=False,
                    sources=list(SOURCES), state="UNBOUND")
        if self._bound:
            source, option, binding_id = self._bound
            view.update(state="SIMULATED", source=source, option_id=option,
                        label=_OPTIONS[source][option], binding_id=binding_id,
                        saved=self._persist is not None)
        elif self._flow:
            flow = self._flow
            source = flow.grant.source
            view.update(source=source, flow_id=flow.flow_id)
            if flow.option is None:
                view.update(state="CHOOSING", choices=[dict(option_id=k, label=v)
                                                      for k, v in _OPTIONS[source].items()])
            else:
                view.update(state="CONFIRMING", option_id=flow.option,
                            label=_OPTIONS[source][flow.option])
        return view

    def status(self):
        with self._lock:
            self._current()
            return self._view()

    def _commit(self, bound):
        if self._persist is not None:
            record = None if bound is None else dict(version=1, source=bound[0], option_id=bound[1])
            self._unknown = True
            require(_invoke(self._persist, record) is True, "BINDING_UNCONFIRMED")
            self._unknown = False
        self._bound = bound

    def apply(self, command: dict) -> dict:
        require(type(command) is dict, "INVALID_BINDING")
        data = command.copy()
        require(all(type(k) is str and type(v) is str for k, v in data.items()),
                "INVALID_BINDING")
        action, source = data.get("action"), data.get("source")
        require(source in SOURCES and action in _FIELDS and set(data) == _FIELDS[action],
                "INVALID_BINDING")
        with self._lock:
            flow = self._current()
            adapter = self._adapters[source]
            if action == "authorize":
                require(not self._bound and not flow, "BINDING_CONFLICT")
                grant = _invoke(adapter.authorize)
                require(type(grant) is LocalGrant and type(grant.source) is str
                        and grant.source == source, "AUTHORIZATION_FAILED")
                self._flow = _Flow(grant, self._clock() + 120, token_hex(16))
            elif action == "unlink":
                require(self._bound and self._bound[0] == source
                        and self._bound[2] == data["binding_id"], "STALE_BINDING")
                require(_invoke(adapter.unlink, self._bound[1]) is True, "UNLINK_FAILED")
                self._commit(None)
            else:
                require(flow and flow.grant.source == source and flow.flow_id == data["flow_id"],
                        "STALE_FLOW")
                if action == "cancel":
                    self._flow = None
                elif action == "select":
                    option = data["option_id"]
                    require(flow.option is None and _valid_option(source, option), "INVALID_OPTION")
                    self._flow = _Flow(flow.grant, flow.deadline, token_hex(16), option)
                else:
                    require(flow.option == data["option_id"], "INVALID_OPTION")
                    self._flow = None
                    require(_invoke(adapter.confirm, flow.grant, flow.option) is True
                            and self._clock() < flow.deadline, "CONFIRM_FAILED")
                    self._commit((source, flow.option, token_hex(16)))
            return self._view()
