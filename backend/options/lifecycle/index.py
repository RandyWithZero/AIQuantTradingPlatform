"""Read-only evidence for the four original option-history-1 files."""

from collections.abc import Iterable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from ..chain import Context, Rejected
from ..market import _check_context
from . import History, _canonical, _digest, _document, _require, replay


_ROOT = Path(__file__).resolve().parents[3]
_EVIDENCE_VERSION = "1.0.0"
_POSITIONS = "contracts/market-v2/examples.json"
_POSITION_FILE_SHA = "d6de535379851f91e137b85a45defbdf90a58eca6ec0242db68a5ba8730c6b95"
# File pins include whitespace and the terminal LF. replay separately checks
# the canonical plan and the canonical position referenced by the history.
_FILES = {
    "US-C": "241d600ee328b764946bc0af4971df844d726577b44d1ee131657da3485f8d71",
    "US-P": "4b01e93611b26430258b31d3a025091bde4501af865d11b3020677b47c0e6067",
    "HK-C": "4bcd7b665471088d25cb31139de96763c2afc2507c847453e415f8a45ea6cdc8",
    "HK-P": "b806cd2e0d1b64ef11a783f951cfce1974086029cc4842a8ad5127577b8fd912",
}


@dataclass(frozen=True)
class EventIndex:
    positions_raw: bytes
    history_raw: bytes
    index_raw: bytes
    pages: tuple[bytes, ...]
    projection: History


def _original(path, digest):
    try:
        raw = (_ROOT / path).read_bytes()
    except OSError as exc:
        raise Rejected("ORIGINAL_MISSING") from exc
    _require(sha256(raw).hexdigest() == digest, "ORIGINAL_MISMATCH")
    return raw


def read_index(*, route: str, context: Context) -> EventIndex:
    """Load pinned originals only. Each page locates one event in history_raw."""
    _check_context(context)
    _require(type(route) is str and route in _FILES, "ROUTE_MISMATCH")
    path = f"fixtures/synthetic/option-lifecycle/{route}.json"
    positions = _original(_POSITIONS, _POSITION_FILE_SHA)
    raw = _original(path, _FILES[route])
    position = _document(positions.decode("utf-8"))[route]
    text = raw.decode("utf-8")
    projection = replay(_canonical(position), text, route=route, context=context)
    history = _document(text)
    reference = {"path": path, "file_sha256": _FILES[route], "plan_sha256": _digest(history)}
    events = [
        {"ordinal": i + 1, "pointer": f"/events/{i}", "event": event}
        for i, event in enumerate(history["events"])
    ]
    # The handoff index preserves the entire original header. The standalone
    # pages below carry extra scope and position evidence for log verification.
    header = {k: value for k, value in history.items() if k != "events"}
    record = {**reference, "header": header, "events": events}
    binding = position["binding"]
    common = {
        **reference,
        "evidence_version": _EVIDENCE_VERSION,
        "format": history["version"],
        "source": history["source"],
        "route": route,
        "contract_id": history["contract_id"],
        "environment": position["environment"],
        "account_id": position["account_id"],
        "schema_version": position["schema_version"],
        "trace_id": position["trace_id"],
        "market": binding["market"],
        "security_type": binding["security_type"],
        "instrument_id": binding["instrument_id"],
        "venue": binding["venue"],
        "currency": binding["currency"],
        "calendar_id": binding["calendar_id"],
        "calendar_version": binding["calendar_version"],
        "position_file": _POSITIONS,
        "position_file_sha256": _POSITION_FILE_SHA,
        "position_pointer": f"/{route}",
        "position_sha256": history["position_sha256"],
        "count": len(events),
    }
    pages = tuple(_canonical({**common, **item}).encode("ascii") for item in events)
    return EventIndex(positions, raw, _canonical(record).encode("ascii"), pages, projection)


class PageRejected(Rejected):
    """Diagnostic evidence only. No partial projection or automatic resume."""

    def __init__(self, reason, prefix, expected, incoming):
        super().__init__(reason)
        self.prefix = prefix
        self.expected = expected
        self.incoming = incoming


def verify_pages(pages: Iterable[bytes], *, route: str, context: Context) -> EventIndex:
    """Re-read originals and verify a complete log, including any late copies."""
    index = read_index(route=route, context=context)
    originals = index.pages
    cursor = 0
    for page in pages:
        prefix = originals[:cursor]
        next_page = originals[cursor] if cursor < len(originals) else None
        if type(page) is not bytes:
            raise PageRejected("PAGE_INVALID", prefix, next_page, page)
        if page in prefix:
            continue
        if page == next_page:
            cursor += 1
            continue
        if page in originals:
            raise PageRejected("SEQUENCE_INVALID", prefix, next_page, page)

        # Parse only for diagnosis. No decoded object can pass the byte check.
        try:
            data = _document(page.decode("ascii"))
        except (UnicodeError, Rejected) as exc:
            raise PageRejected("PAGE_INVALID", prefix, next_page, page) from exc
        if (data.get("evidence_version"), data.get("format"), data.get("schema_version")) != (
            _EVIDENCE_VERSION, index.projection.version, context.schema_version
        ):
            raise PageRejected("VERSION_INVALID", prefix, next_page, page)
        if data.get("route") != route:
            raise PageRejected("ROUTE_MISMATCH", prefix, next_page, page)
        event = data.get("event")
        if isinstance(event, dict):
            for row, original in zip(index.projection.rows, originals, strict=True):
                if row.event_id == event.get("id"):
                    raise PageRejected("EVENT_CONFLICT", prefix, original, page)
        raise PageRejected("PAGE_INVALID", prefix, next_page, page)
    if cursor != len(originals):
        raise PageRejected("PAGE_MISSING", originals[:cursor], originals[cursor], None)
    return index
