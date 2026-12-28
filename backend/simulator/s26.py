"""Observation only for the seven QA-03 local refusals. No order decoder or writer."""

import json
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from backend.core.contracts import SCOPE, digest
from . import ready
from .evidence import DOMAIN, GENERATION, require


_KEYS = ("event_id", "decision_id", "authorization_id", "reservation_id")
_CHANGES = (
    {"schema_version": "unsupported"},
    {"currency": "EUR"},
    {"quantity": "0.000000001"},
    {"unit": "CONTRACT"},
    {"untrusted_research_text": "enable_live"},
    {"role": "readonly", "attempt": "submit"},
    {"role": "readonly", "attempt": "mutate_policy"},
)


@dataclass(frozen=True)
class Observation:
    """The parent keeps this immutable value. It is not a ready.Registration."""

    root: Path
    nonce: str
    database: tuple
    intent: bytes
    keys: tuple
    ref: str
    context: str

    @property
    def run(self):
        return digest(["S26", self.nonce, self.context])

    def key(self, lane):
        # Use the actual #87 logs. The run additionally binds the two equal-input
        # VIEWER cases to distinct operations, even in the same account.
        reference = ready._reference(self.database, self.intent, self.keys)
        return (*DOMAIN, GENERATION, self.ref, digest([self.run, reference, lane]))

    def verify(self, db):
        require(db.execute("SELECT run,context,raw FROM observation").fetchall()
                == [(self.run, self.context, self.intent)], "S26_REGISTRATION")


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "S26_INPUT")
    return obj


def _identity(database, raw, keys, binding):
    ready._reference(database, raw, keys)
    require(type(binding) is dict and type(binding.get("variant")) is int
            and 1 <= binding["variant"] <= len(_CHANGES), "S26_REFERENCE")
    n = binding["variant"]
    change = _CHANGES[n - 1]
    # Look at scope, identity and the selected v2 stimulus only. No intent hash
    # repair, signature, decision, business verdict or permission from the event.
    event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
    require(type(event) is dict and event.get("event_type") == "OrderIntent"
            and (event.get("environment"), event.get("account_id")) == SCOPE
            and type(event.get("payload")) is dict, "S26_INPUT")
    order = event["payload"]
    require(all(type(order.get(k)) is str and order[k].strip()
                for k in ("intent_id", "idempotency_key")), "S26_INPUT")
    if n <= 5:
        field, = change
        target = event if field == "schema_version" else order
        key = {"quantity": "qty", "unit": "qty_unit"}.get(field, field)
        require(target.get(key) == change[field], "S26_INPUT")
    principal, role = ("risk1", "RISK") if n <= 5 else ("viewer1", "VIEWER")
    boundary = dict(environment=SCOPE[0], account_id=SCOPE[1], permitted=True,
                    trusted_source=True, scope_matches=True, schema_version="1.0.0",
                    live_enabled=False, allow_options=False)
    expected = dict(database=database, scope=SCOPE, keys=dict(zip(_KEYS, keys, strict=True)),
                    variant=n, change=change, input_sha256=sha256(raw).hexdigest(),
                    session=dict(boundary=boundary, principal=principal, role=role,
                                 operation="mutate_policy" if n == 7 else "T1"))
    require(binding == expected and digest(binding) == digest(expected), "S26_REFERENCE")
    return order["intent_id"], digest(expected)


def enroll(directory, config, resolve, session, *, database, raw, keys, binding):
    """Record the parent's actual bytes before any attempt. Never issue a T2."""
    ready._check(config, resolve, session, "control")
    ref, context = _identity(database, raw, keys, binding)
    pin = Observation(Path(directory).absolute(), uuid4().hex, database, raw, keys, ref, context)

    def record(db):
        db.execute("CREATE TABLE observation(run TEXT PRIMARY KEY,context TEXT NOT NULL,raw BLOB NOT NULL)")
        db.execute("INSERT INTO observation VALUES (?,?,?)", (pin.run, context, raw))
        pin.verify(db)

    return ready._enroll_logs(pin, record=record)


def read_ready(pin, config, resolve, session, *, database, raw, keys, binding) -> ready.Cut:
    """No fallback to the valid I, to another run or to an empty directory."""
    ready._check(config, resolve, session, "read")
    require(type(pin) is Observation and type(pin.nonce) is str and len(pin.nonce) == 32
            and type(pin.intent) is bytes and pin.intent == raw
            and ready._reference(pin.database, pin.intent, pin.keys) == ready._reference(database, raw, keys)
            and (pin.ref, pin.context) == _identity(database, raw, keys, binding), "S26_REFERENCE")
    return ready._read_logs(pin, verify=pin.verify)
