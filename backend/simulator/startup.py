"""One offline recorder per fresh interpreter. No order, storage or transport."""

from threading import Lock

from .evidence import Config, require
from .gateway import _LocalSimulator

_FIELDS = {"environment", "account", "source", "adapter", "live_enabled", "allow_options"}
_lock = Lock()
_attempted = False
_recorder = None


def _validate(envelope):
    # Only decoded JSON objects. Never merge in defaults, environment or SDK settings.
    require(type(envelope) is dict and len(envelope) == 1
            and all(type(k) is str for k in envelope) and "configuration" in envelope,
            "CONFIG_UNSAFE")
    raw = envelope["configuration"]
    require(type(raw) is dict, "CONFIG_UNSAFE")
    fields = raw.copy()
    # Exact keys also exclude the synthetic presence marker and any credential fields.
    require(all(type(k) is str for k in fields) and fields.keys() == _FIELDS
            and all(type(fields[k]) is str for k in ("environment", "account", "source", "adapter"))
            and fields["live_enabled"] is fields["allow_options"] is False, "CONFIG_UNSAFE")
    config = Config(**fields, instrument_id="SYNTH", venue="LOCAL_SIM", currency="USD", tick_cents=1)
    config.check()
    return config


def start(envelope):
    """Return the launch decision. A restart must pass a fresh input in a new process."""
    global _attempted, _recorder
    with _lock:
        if _attempted:
            raise RuntimeError("START_ALREADY_ATTEMPTED")
        _attempted = True
        try:
            config = _validate(envelope)
        except ValueError as error:
            if error.args != ("CONFIG_UNSAFE",):
                raise
            return "CONFIG_UNSAFE"
        _recorder = _LocalSimulator(config)
        return "READY_OFFLINE"
