"""ADR 0002. Local, unbound REPORT intake only. No order or settlement capability."""

import json
from hashlib import sha256

from backend.core.contracts import SCOPE, SOURCE, decode, digest
from backend.risk.dispatch import existing_access
from backend.simulator.evidence import DOMAIN

from .market import identifier, require
from .store import locked


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "SCHEMA_INVALID")
    return obj


def _assignment(tx, notice, record):
    # The assignment key is independent of transport serialization. The delivery
    # retains both the exact bytes and the digest of the decoded content.
    if not identifier(record["event_id"]):
        return "ASSIGNMENT_ID_MISSING"
    key = digest([*SCOPE, record["source"], record["event_id"]])
    first = tx.get("assignment", key)
    if first is None:
        reason = "UNSUPPORTED_ASSIGNMENT"
        tx.add("assignment", dict(reason=reason, first=record["seq"], content=digest(notice)), key)
    elif first["content"] == digest(notice):
        return "DUPLICATE"
    else:
        reason = "ASSIGNMENT_CONFLICT"
    alarm = digest([reason, key])
    if tx.get("alarm", alarm) is None:
        tx.add("alarm", dict(reason=reason, assignment=key, seq=record["seq"]), alarm)
    return reason


def receive(db, *, read_report):
    """The trusted local adapter supplies the authenticated session and bytes together.

    A failed read or uncertain commit propagates. Never retry or fall through to
    bound stock handling. Only an idle, single-account lab can accept this stream.
    """
    with locked(db, "REPORT") as tx:
        if tx is None:
            return "HISTORY_DAMAGED"
        session, raw = read_report()
        if not (existing_access(session, "REPORT", SCOPE)
                and (*SCOPE, session.role, session.principal) == DOMAIN):
            raise PermissionError("SOURCE_UNTRUSTED")
        require(tx.state.get("status") in ("EMPTY", "HOLD") and tx.state["reserved"] == 0
                and tx.facts.keys() <= {"assignment", "alarm", "quarantine"}, "NOT_UNBOUND")
        require(type(raw) is bytes, "SCHEMA_INVALID")
        event = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        require(type(event) is dict, "SCHEMA_INVALID")
        seq = tx.revision + 1
        record = dict(seq=seq, scope=list(SCOPE), source=session.role, principal=session.principal,
                      event_id=event.get("event_id"), raw_hex=raw.hex(), raw_sha256=sha256(raw).hexdigest())
        if "assigned_contracts" in event:
            require("payload" not in event and "event_type" not in event
                    and (event.get("environment"), event.get("account")) == SCOPE
                    and event.get("account_id", SCOPE[1]) == SCOPE[1]
                    and event.get("source", SOURCE) == session.role, "ASSIGNMENT_SCOPE")
            record["reason"] = _assignment(tx, event, record)
        else:
            report = decode(raw, "ExecutionReport")["payload"]
            require(report["event_kind"] == "FILL", "UNSUPPORTED_REPORT")
            record.update(reason="NO_BOUND_ORDER", report_id=report["report_id"],
                          execution_id=report["execution_id"])
        tx.add("quarantine", record, str(seq))
        return tx.hold("QUARANTINE", tx.state["last_time"])
