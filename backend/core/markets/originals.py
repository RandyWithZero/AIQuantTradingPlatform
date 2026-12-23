"""Independent reads for ADR 0004. The transport never supplies an authority."""

from dataclasses import asdict
from hashlib import sha256

from backend.data.outbox import SCOPE, digest
from backend.oms import store
from backend.oms.market import Request, identifier, require
from backend.oms.proof import (JournalHead, acceptance, callback_bounds, verify_append,
                               verify_cut)
from backend.simulator.markets.evidence import STOCKS, Config
from backend.simulator.markets.handoff import Binding, check_handoff, mark
from backend.simulator.proof import Snapshot

from .samples import decode


DOMAIN = (*SCOPE, "LOCAL_SIM")


def same(actual, expected, reason):
    # JSONB reads turn tuples into arrays. Keep booleans distinct from integers.
    require(digest(actual) == digest(expected), reason)


def opening(account, lab):
    """Bind the two T1 records to Shield's separate, immutable issuance book."""
    source = account.state["source"]
    same(source, dict(name="LOCAL_SIM", instance=lab.source.instance_id,
                      generation=lab.source.generation), "SOURCE_CHANGED")
    issues = lab.issuer.issuances
    require(len(issues) == 2 and {i.route for i in issues} == set(STOCKS), "ISSUANCE_MISSING")
    for field in ("decision_id", "authorization_id", "reservation_id"):
        require(len({getattr(i.approval, field) for i in issues}) == 2, "ISSUANCE_CONFLICT")
    orders = {}
    for issue in issues:
        route, a, hold = issue.route, issue.approval, issue.hold
        tx = store.order_view(account, route)
        same(tx.get("issuance"), asdict(issue), "ISSUANCE_MISMATCH")
        same(asdict(issue.source), source, "SOURCE_CHANGED")
        origin = tx.get("origin")
        same(origin["approval"], asdict(a), "APPROVAL_MISMATCH")
        req = origin["request"]
        require(issue.scope == hold.scope == SCOPE and issue.version == "1.0.0"
                and issue.original_hash == digest(origin) and issue.trace_id == origin["trace_id"]
                and issue.key == req["key"] and req["intent_id"] == hold.intent_id
                and a.intent_hash == digest(req) and a.generation == issue.source.generation
                and a.currency == hold.currency == ("USD" if route == "US-S" else "HKD")
                and a.reservation_id == hold.reservation_id
                and a.amount_minor == hold.reserved_cents == origin["qty"] * origin["limit"]
                and hold.shares == origin["qty"] and hold.limit_cents == origin["limit"]
                and a.cash_minor >= a.amount_minor > 0, "RESERVATION_MISMATCH")
        orders[route] = dict(issuance=issue.digest(), origin=origin, source=source)
    return orders


def verify_consumptions(account, orders):
    """Check the entire T2 namespace in the same committed snapshot as H7."""
    reason = "CONSUMPTION_MISMATCH"
    expected = set()
    attempts = set()
    for route, order in orders.items():
        tx = store.order_view(account, route)
        # A peer can still be READY when a crashed CALL is recovered. T2
        # writes the pair atomically, so neither half may exist on its own.
        if tx.state["status"] in ("PENDING", "READY", "CLOSED"):
            require(not tx.get("mapping"), reason)
            continue
        expected.update((route + ":attempt", route + ":consumption"))
        for kind in ("attempt", "consumption"):
            require(set(tx.facts.get(kind, {})) == {"one"}, reason)
        attempt = tx.get("attempt")
        value = attempt["value"]
        key = value["attempt_id"]
        require(identifier(key) and key not in attempts
                and attempt["instance"] == order["source"]["instance"]
                and attempt["hash"] == digest(value)
                and value["binding_hash"] == digest(order["origin"]), reason)
        attempts.add(key)
        authorization = order["origin"]["approval"]["authorization_id"]
        require(tx.get("work")["authorization_id"] == authorization, reason)
        same(tx.get("consumption"), dict(authorization_id=authorization, consumed_by=key), reason)
        if tx.get("mapping"):
            ticket = tx.get("mapping")["ticket"]
            require(ticket["authorization_id"] == authorization, reason)
            same(ticket["attempt"], value, reason)

    # order_view filters by route, so also reject unscoped and foreign facts.
    actual = {kind for kind in account.facts if kind.rsplit(":", 1)[-1] in ("attempt", "consumption")}
    require(actual == expected, reason)


def _original(tx, source, ref):
    """Recompute the binding and six markers from the retained H3, not the ACK."""
    evidence = source.evidence(ref)
    ticket = tx.get("mapping")["ticket"]
    require(evidence["version"] == "1.0.0" and evidence["scope"] == DOMAIN
            and evidence["instance"] == ticket["instance"] == source.instance_id
            and evidence["generation"] == ticket["generation"] == source.generation
            and ticket["ref"] == ref, "SOURCE_CHANGED")
    mapped = acceptance(evidence["accepted"], ticket)
    same(mapped, tx.get("mapping"), "ACCEPTANCE_MISMATCH")
    proof, order = evidence["proof"], evidence["order"]
    require(proof.grant.digest() == mapped["order_id"], "GRANT_MISMATCH")
    for name in ("origin", "attempt", "consumption", "work"):
        same(tx.get(name), getattr(proof, name), "HANDOFF_MISMATCH")
    for name in ("receipt", "outbox"):
        same(tx.get(name), proof.work, "WORK_MISMATCH")
    require(tx.get("consumption")["consumed_by"] == ticket["attempt"]["attempt_id"]
            and tx.get("attempt")["instance"] == source.instance_id, "CONSUMPTION_MISMATCH")
    # CALL can roll back after the source has accepted. Never backfill it.
    if tx.get("call") is not None or tx.get("guard") is not None:
        same(tx.get("call")["ticket"], ticket, "TICKET_MISMATCH")
        same(tx.get("call")["clearance"]["grant"], asdict(proof.grant), "GRANT_MISMATCH")
        same(tx.get("guard"), dict(grant=asdict(proof.grant), review=asdict(proof.review),
                                   observation=asdict(proof.observation)), "GUARD_MISMATCH")
    r = proof.origin["request"]
    request = Request(r["route"], ref, r["key"], r["expires_at"], r["quote"].encode())
    binding = Binding(Config(*SCOPE, False, False, ticket["route"]), order, request)
    binding.check()
    issued = tx.get("issuance")
    same(binding.hashes(), dict(quote=issued["quote_hash"], risk=issued["request_hash"],
                                oms=issued["approval"]["intent_hash"], order=issued["order_hash"]),
         "SUBMISSION_MISMATCH")
    risk = dict(key=r["key"], intent_id=ref, strategy_run_id="run", strategy_version="v2",
                expires_at=r["expires_at"], quote_hash=issued["quote_hash"], raw=r["quote"])
    same(tx.get("submission"), dict(risk=risk, order=dict(asdict(order), raw=r["quote"])),
         "SUBMISSION_MISMATCH")
    rows = []
    mark(rows, "BOUND", [SCOPE, "LOCAL_SIM", source.instance_id, source.generation,
                         ref, ticket["route"], order.digest()])
    check_handoff(binding, ticket, proof, proof.review.now, rows)
    same(evidence["records"][:6], rows, "MARKER_MISMATCH")
    return evidence


def confirmed(account, source, route):
    """Check committed H7 against the current independent source under both locks."""
    tx = store.order_view(account, route)
    state = tx.state
    require(tx.get("mapping") is not None, "MISSING_ACCEPTANCE")
    ref = tx.get("origin")["request"]["intent_id"]
    e = _original(tx, source, ref)
    w = state["watermark"]
    cut = tx.get("confirmation", str(w))
    saved = tx.get("source", str(w))
    require(cut and saved and state["since"] is None, "MISSING_CONFIRMATION")
    snap = Snapshot(**cut)
    rev = snap.manifest["revision"]
    require(0 < rev <= account.revision and w == snap.watermark, "WATERMARK_MISMATCH")
    bounds = callback_bounds(tx.facts.get("delivery", {}), state["deliveries"], rev, w)
    older = [int(k) for k in tx.facts["confirmation"] if int(k) < w]
    prior = tx.get("confirmation", str(max(older))) if older else None
    status, fills, remainder = verify_cut(snap, tx.get("origin"), tx.get("mapping"), rev,
                                          prior, bounds)
    verify_append(JournalHead(**saved["before"]), JournalHead(**saved["after"]),
                  tx.get("mapping")["ticket"], snap.records)
    same(saved["after"], asdict(source.head(ref)), "STALE_CUT")
    same(snap.records, e["records"], "PREFIX_CHANGED")
    same(saved["proof"], asdict(e["proof"]), "HANDOFF_MISMATCH")
    same(fills, e["fills"], "FILL_MISMATCH")
    same(fills, tx.facts.get("fill", {}), "FILL_MISMATCH")
    events = e["events"]
    require(events and tuple(x.encode() for x in saved["events"]) == events
            and events == source.replay(ref, tuple(range(1, len(events) + 1)))
            and saved["lost_ack"] is e["lost_ack"] and state["status"] == status
            and source.complete(ref, snap, rev) is True, "STALE_CUT")
    released = tx.get("release")
    if released:
        require(status == "CANCELLED" and released["amount_minor"] == remainder
                and released["reservation_id"] == tx.get("work")["reservation_id"]
                and released["reason"] == status and released["watermark"] <= w, "RELEASE_MISMATCH")
    require(state["reserved"] == (0 if released else remainder), "RESERVATION_MISMATCH")
    return tx, e, snap


def report(account, source, route, proof, raw):
    require(proof, "MISSING_ACCEPTANCE")
    tx = store.order_view(account, route)
    require(tx.get("mapping") is not None, "MISSING_ACCEPTANCE")
    same(decode(proof), tx.get("mapping"), "ACCEPTANCE_MISMATCH")
    tx, e, snap = confirmed(account, source, route)
    ticket = tx.get("mapping")["ticket"]
    doc = decode(raw)
    seq = doc["sequence"]
    require(type(seq) is int and 1 <= seq <= len(e["events"]) and e["events"][seq-1] == raw,
            "ORIGINAL_MISMATCH")
    require(doc["source"] == "SIM-02" and (doc["environment"], doc["account_id"]) == SCOPE
            and doc["contract_id"] == route and doc["order_id"] == tx.get("mapping")["order_id"]
            and doc["order_ref"] == ticket["ref"] and doc["attempt_id"] == ticket["attempt"]["attempt_id"]
            and doc["authorization_id"] == ticket["authorization_id"]
            and doc["order_digest"] == tx.get("issuance")["order_hash"]
            and doc["quote_digest"] == tx.get("issuance")["quote_hash"], "BINDING_MISMATCH")
    fill = None
    if doc["kind"] == "FILL":
        fill = tx.get("fill", doc["execution_id"])
        require(fill and fill["qty_delta"] == doc["qty_delta"]
                and fill["price_minor"] == doc["price_minor"] and fill["fee_minor"] == 0
                and doc["gross_minor"] == fill["qty_delta"] * fill["price_minor"], "FILL_MISMATCH")
    else:
        require(doc["kind"] == "STATUS", "CORRECTION_REVIEW")
    return dict(version="1.0.0", revision=account.revision, watermark=snap.watermark,
                manifest=digest(snap.manifest), sequence=seq, raw_sha256=sha256(raw).hexdigest(),
                ticket=ticket, order_id=doc["order_id"], fill=fill)


def reconcile(account, source, balances, executions):
    """No inference from a single CANCELLED. Rebuild every row, including the other route."""
    orders, reserved, fills = {}, {}, {}
    for route in STOCKS:
        tx, e, snap = confirmed(account, source, route)
        ref = tx.get("work")["ref"]
        order, = snap.pages[1]["rows"]
        require(not e["cancel_pending"] and order["cumulative"] == balances["shares"][route],
                "ACCOUNT_MISMATCH")
        orders[ref] = dict(order, cancel_pending=False, head=asdict(source.head(ref)),
                           manifest=snap.manifest)
        currency = tx.get("origin")["approval"]["currency"]
        reserved[currency] = order["leaves"] * tx.get("origin")["limit"] if order["status"] == "OPEN" else 0
        require(not fills.keys() & e["fills"].keys(), "EXECUTION_CONFLICT")
        fills.update(e["fills"])
    same(fills, executions, "EXECUTION_MISMATCH")
    expected = dict(version="1.0.0", scope=DOMAIN, instance=source.instance_id,
                    generation=source.generation, cash=balances["cash"], shares=balances["shares"],
                    reserved=reserved, orders=orders, executions=executions)
    cut = source.account()
    same(cut, expected, "ACCOUNT_MISMATCH")
    require(source.complete_account(cut) is True, "STALE_ACCOUNT")
    return cut
