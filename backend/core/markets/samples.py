"""Private CORE-02 fixture vocabulary. No shared event schema changes."""

import json
import re
from hashlib import sha256
from pathlib import Path


_EXAMPLES = Path(__file__).resolve().parents[3] / "contracts/market-v2/examples.json"
_SHA = "d6de535379851f91e137b85a45defbdf90a58eca6ec0242db68a5ba8730c6b95"


def example(route):
    raw = _EXAMPLES.read_bytes()
    if sha256(raw).hexdigest() != _SHA:
        raise RuntimeError("PLAN_CHANGED")
    return json.loads(raw)[route]


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError
    return obj


def _invalid(token):
    raise ValueError


def decode(raw):
    try:
        obj = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                         parse_float=_invalid, parse_constant=_invalid)
        if isinstance(obj, dict):
            return obj
    except (ValueError, RecursionError) as exc:
        raise ValueError("INVALID_DOCUMENT") from exc
    raise ValueError("INVALID_DOCUMENT")


def identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value)


def positive(value):
    return type(value) is int and 1 <= value <= 999_999_999
