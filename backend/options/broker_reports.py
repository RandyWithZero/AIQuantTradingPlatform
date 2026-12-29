"""Synthetic option observations only. The two local layouts are not SDK formats."""

import json
from dataclasses import dataclass

from backend.core.markets.samples import decode, identifier

from .chain import Context, Rejected
from .market import MarketPreview, _check_context, preview_market


# Keep the complete market-v2 binding and all six references on the wire.
# Source-specific names map to the same contract count and premium quote.
_COMMON = {"schema_version", "environment", "account_id", "trace_id", "contract_id",
           "stages", "lots"}
_FIELDS = {
    "IBKR": {"contract": "binding", "position": "qty", "priceMinor": "price_minor",
             "action": "side", "at": "as_of"},
    "TIGER": {"instrument": "binding", "held_contracts": "qty", "price_minor": "price_minor",
              "side": "side", "at": "as_of"},
}


@dataclass(frozen=True, slots=True)
class OptionReport:
    source: str
    account_id: str
    event_id: str
    preview: MarketPreview

    @property
    def status(self):
        return self.preview.status


def convert_option(source: str, raw: bytes, *, route: str, context: Context) -> OptionReport:
    """Convert a single local observation using an independently selected source and route."""
    _check_context(context)
    if type(source) is not str or source not in _FIELDS:
        raise Rejected("SOURCE_UNTRUSTED")
    if type(raw) is not bytes:
        raise Rejected("SCHEMA_INVALID")
    try:
        data = decode(raw)
    except ValueError as exc:
        raise Rejected("SCHEMA_INVALID") from exc
    if data.pop("source", None) != source:
        raise Rejected("SOURCE_UNTRUSTED")
    if data.pop("live_enabled", None) is not False or data.pop("allow_options", None) is not False:
        raise Rejected("CONFIG_UNSAFE")
    event_id = data.pop("event_id", None)
    fields = _FIELDS[source]
    if not identifier(event_id) or set(data) != _COMMON | fields.keys():
        raise Rejected("SCHEMA_INVALID")

    snapshot = {key: data[key] for key in _COMMON}
    snapshot.update({name: data[key] for key, name in fields.items()})
    preview = preview_market(json.dumps(snapshot), route=route, context=context)
    return OptionReport(source, context.account_id, event_id, preview)
