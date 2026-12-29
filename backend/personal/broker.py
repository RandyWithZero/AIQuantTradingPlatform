"""Single-flight synthetic stock execution. Never recreate a lost source to retry."""
import json
from dataclasses import asdict
from datetime import timedelta
from hashlib import sha256
from pathlib import Path
from typing import Protocol
from uuid import uuid4

from backend.data.market_quotes import screen
from backend.data.outbox import SCOPE, digest
from backend.oms import market, proof
from backend.options.chain import Context
from backend.risk.dispatch import Attempt, Fence, Lease
from backend.risk.markets.checks import Evidence, Request
from backend.risk.markets.issuance import Locked, Source as Identity, Submission
from backend.risk.markets.issuer import StockIssuer
from backend.risk.model import Limits, Mandate, Portfolio, Session
from backend.simulator.markets.evidence import Config, Order, encode, instant, require
from backend.simulator.markets.handoff import Binding, Handoff
from backend.simulator.markets.journal import Source
from backend.simulator.proof import Snapshot


class Broker(Protocol):
    """Local coordinator boundary. IBKR and Tiger have no implementation or selector."""
    def issue(self) -> dict: ...
    def claim(self) -> dict: ...
    def execute(self) -> dict: ...


EXAMPLES = Path(__file__).resolve().parents[2] / "contracts/market-v2/examples.json"
FEE = 100  # Local account expense per full fill, outside the zero-fee market-v2 source.


def quote_bytes(config, tick):
    route, qty = config["route"], config["qty"]
    at, price = tick["at"], tick["price_minor"]
    template = json.loads(EXAMPLES.read_bytes())[route]
    rule = template["binding"]
    require(qty % rule["lot_size"] == 0, "QUANTITY_INVALID")
    snapshot = dict(template, as_of=at, price_minor=price, qty=qty, lots=qty // rule["lot_size"])
    return encode(dict(snapshot=snapshot, snapshot_id=digest(tick), received_at=at, available_at=at,
                       license="SYNTHETIC_ONLY", adjustment_version="raw-v1", delayed=False,
                       bid_minor=price - rule["tick_minor"], ask_minor=price))


def submission(config, tick, key, ref):
    raw = quote_bytes(config, tick)
    route, qty = config["route"], config["qty"]
    at, price = tick["at"], tick["price_minor"]
    snapshot = json.loads(raw)["snapshot"]
    expiry = (instant(at) + timedelta(seconds=10)).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    risk = Request(key, ref, "run", "v2", expiry, sha256(raw).hexdigest(), raw)
    order = Order(ref, route, raw, qty, snapshot["lots"], price)
    order.screen_at(route, at)
    return Submission(risk, market.Request(route, ref, key, expiry, raw), order)


class Simulator:
    """One original SIM-03 source per intent. The engine holds the exclusive account lock."""

    def __init__(self, config, tick, key, ref, read, account, *, fault=None, decision_at=None):
        self.config, self.ref = config, ref
        self.now = tick["at"] if decision_at is None else decision_at
        self.read, self.account = read, account
        self.route = config["route"]
        self.sub = submission(config, tick, key, ref)
        self.binding = Binding(Config(*SCOPE, False, False, self.route), self.sub.order, self.sub.request, fault)
        self.source = Source(str(uuid4()), [self.binding], self._handoff, lambda ref: self.now)
        self.identity = Identity("LOCAL_SIM", self.source.instance_id, self.source.generation)
        self.lease = Lease("relay", 1, self.sub.request.expires_at)
        self.issuer = StockIssuer(self._evidence, self._locked)
        self.ticket = self.call = self.guard = None

    def _evidence(self, stage, route):
        require(route == self.route, "ROUTE_MISMATCH")
        role = {"T1": "RISK", "T2": "EXECUTOR", "CALL": "EXECUTOR", "H3": "LOCAL_SIM"}[stage]
        session = Session(Context(*SCOPE, True, True, True, "2.0.0", False, False), "relay", role, stage)
        c, history, cash, shares, recent, loss = self.account()
        stock = json.loads(history)["snapshot"]["binding"]
        currency = stock["currency"]
        portfolio = Portfolio(SCOPE, self.ref, self.now, currency, cash, shares, 0, (), loss, loss, recent, True)
        # The gateway reserves gross only. Keep room for the separate local fee.
        limits = Limits(c["max_shares"], min(c["max_order_minor"], max(0, cash - FEE)),
                        c["max_shares"], 1_000_000,
                        10000, 10, 100_000, 100_000, 5)
        mandate = Mandate(SCOPE, "run", "v2", stock["market"], stock["instrument_id"], "STOCK",
                          "BUY", "LIMIT", "DAY", currency, stock["tick_minor"], 0,
                          self.now, self.sub.request.expires_at, 1, digest(c), limits)
        return Evidence(session, self.now, 0, (history,), mandate, portfolio, 1, digest(c),
                        True, True, True, True, True, False, False, False)

    def _locked(self, stage, route, key, ref):
        require((route, key, ref) == (self.route, self.sub.risk.key, self.ref), "INTENT_CONFLICT")
        row = self.read(key, ref)
        if stage == "T1":
            require(row is None, "INTENT_CONFLICT")
            return Locked(SCOPE, True, True, self.now, self.identity, (), (), (), None, None, None, None)
        issued, work = row["issued"], row["work"]
        original = digest(row["origin"])
        require(row["decision_at"] == self.now
                and original == issued["original_hash"] == work["binding_hash"]
                and row["state"]["reserved"] == issued["hold"]["reserved_cents"]
                and row["state"]["lease"] == asdict(self.lease), "BINDING_CHANGED")
        attempted = stage != "T2"
        attempt = self.attempt if attempted else None
        terminal = self.source.terminal(ref)
        fence = Fence(SCOPE, issued["approval"]["issuer"], original,
                      (work["intent_id"], work["ref"], work["authorization_id"], work["reservation_id"]),
                      self.lease, True, True, terminal.empty_for(self.identity.instance, self.identity.generation, ref),
                      row["state"]["status"], attempt, row.get("attempt", {}).get("hash"),
                      row.get("consumption", {}).get("consumed_by"), "attempt" not in row)
        fingerprint = digest(issued)
        return Locked(SCOPE, True, True, self.now, self.identity, (fingerprint,), (fingerprint,),
                      ((fingerprint, row["state"]["reserved"]),), fence, terminal,
                      digest(self.ticket) if attempted else None, self.call.grant if stage == "H3" else None)

    def issue(self):
        with self.source.lock:
            result = self.issuer.check("T1", self.route, self.sub)
        row = dict(audit=[asdict(result.audit)], raw=self.sub.order.raw.decode(), decision_at=self.now)
        if result.audit.primary != "SIM_ISSUED":
            return dict(row, status="REJECTED", reason=result.audit.primary)
        issued = result.issued
        approval = issued.approval
        origin = market.validate(self.sub.request, result.clearance.observation)
        work = dict(environment=SCOPE[0], account_id=SCOPE[1], route=self.route, intent_id=self.ref,
                    ref=self.ref, authorization_id=approval.authorization_id,
                    reservation_id=approval.reservation_id, binding_hash=issued.original_hash)
        state = dict(status="READY", reserved=approval.amount_minor, frozen=False, since=None,
                     last_time=self.now, lease=asdict(self.lease))
        return dict(row, status="READY", reason=None, issued=asdict(issued), origin=origin, work=work, state=state)

    def _check(self, stage, presented):
        result = self.issuer.check(stage, self.route, self.sub, presented)
        require(result.audit.primary == "SIM_RECHECKED" and result.clearance is not None, result.audit.primary)
        return result.clearance

    def claim(self):
        row = self.read(self.sub.risk.key, self.ref)
        with self.source.lock:
            self._check("T2", self.lease)
        self.attempt = Attempt(str(uuid4()), row["work"]["binding_hash"], self.lease, self.now)
        value = asdict(self.attempt)
        row["state"]["status"] = "ATTEMPTED"
        return dict(row, status="ATTEMPTED", audit=[asdict(a) for a in self.issuer.audit],
                    attempt=dict(value=value, hash=digest(value), instance=self.identity.instance),
                    consumption=dict(authorization_id=row["work"]["authorization_id"],
                                     consumed_by=self.attempt.attempt_id))

    def _guard(self):
        self.guard = self._check("H3", self.attempt)
        return self.guard.grant == self.call.grant and self.guard.review == self.call.review

    def _handoff(self, ref):
        row = self.read(self.sub.risk.key, ref)
        issued = row["issued"]
        hashes = dict(quote=issued["quote_hash"], risk=issued["request_hash"],
                      oms=issued["approval"]["intent_hash"], order=issued["order_hash"])
        return Handoff(row["origin"], row["work"], row["attempt"], row["consumption"], row["state"],
                       self.guard.observation, hashes, self.call.grant, self.guard.review)

    def execute(self):
        ref, source, order = self.ref, self.source, self.sub.order
        row = self.read(self.sub.risk.key, ref)
        self.ticket = dict(row["work"], attempt=row["attempt"]["value"], instance=row["attempt"]["instance"],
                           generation=self.identity.generation)
        with source.lock:
            self.call = self._check("CALL", self.attempt)
            try:
                response = source.submit(self.ticket, self._guard)
            except TimeoutError:
                row["lost_ack"] = True
                source.reconnect(ref)
                response = None
            mapped = source.lookup(ref)
            accepted = proof.acceptance(mapped, self.ticket)
            if row.get("lost_ack"):
                before = source.head(ref)
                current = source.query(ref, 1)
                require(source.complete(ref, current, 1), "STALE_BARRIER")
                proof.verify_append(before, source.head(ref), self.ticket, current.records)
                status, fills, _ = proof.verify_cut(current, row["origin"], accepted, 1, None, {})
                require(status == "OPEN" and not fills, "UNEXPECTED_MATCH")
            else:
                require(response == mapped, "ACK_CONFLICT")
            raw = source.match(ref, row["execution_id"], order.qty, order.price_minor)
            before = source.head(ref)
            cut = source.query(ref, 1)
            require(source.complete(ref, cut, 1), "STALE_BARRIER")
            proof.verify_append(before, source.head(ref), self.ticket, cut.records)
            ack, fill = source.replay(ref, (1, 2))
            require(fill == raw, "CALLBACK_MISMATCH")
            row.update(status="CONFIRMED", audit=[asdict(a) for a in self.issuer.audit],
                       counts=source.counts()[ref],
                       accepted=accepted, snapshot=asdict(cut), ack=ack.decode(), callback=fill.decode())
            verified_fill(row)
            return row


def verified_fill(row):
    """Replay only the original verified seven streams. Never call submit on recovery."""
    accepted = row["accepted"]
    ticket, origin = accepted["ticket"], row["origin"]
    # Legacy orders always executed at the quote instant. Never infer a missing
    # replay time from the callback being checked.
    now = row.get("decision_at", row["at"])
    quote = screen(row["route"], now, row["raw"].encode())
    tick = {k: row[k] for k in ("route", "at", "price_minor")}
    require(quote.as_of == row["at"] and quote.snapshot_id == digest(tick)
            and now == origin["approval"]["valid_from"] == ticket["attempt"]["claimed_at"]
            and [a["stage"] for a in row["audit"]] == ["T1", "T2", "CALL", "H3"]
            and all(a["at"] == now for a in row["audit"]), "CLOCK_MISMATCH")
    require(row["fee_minor"] == FEE and row["order_id"] == "I" + row["key"]
            and row["execution_id"] == "X" + row["key"]
            and origin["request"]["key"] == row["key"] and origin["request"]["quote"] == row["raw"]
            and row["issued"]["approval"] == origin["approval"]
            and row["issued"]["mandate"]["policy_hash"] == digest(row["config"])
            and digest(origin) == row["issued"]["original_hash"] == ticket["binding_hash"]
            and ticket["ref"] == row["order_id"] == row["work"]["ref"]
            and ticket["attempt"] == row["attempt"]["value"]
            and ticket["attempt"]["attempt_id"] == row["consumption"]["consumed_by"]
            and ticket["authorization_id"] == row["consumption"]["authorization_id"]
            and ticket["reservation_id"] == origin["approval"]["reservation_id"], "ORDER_MISMATCH")
    status, fills, held = proof.verify_cut(Snapshot(**row["snapshot"]), origin, accepted, 1, None, {})
    require(status == "FILLED" and held == 0 and list(fills) == [row["execution_id"]], "INCOMPLETE_FILL")
    event = fills[row["execution_id"]]
    for seq, field, status in ((1, "ack", "ACK"), (2, "callback", "FILLED")):
        msg = json.loads(row[field])
        require((msg["environment"], msg["account_id"]) == SCOPE and msg["source"] == "SIM-02"
                and msg["authorization_id"] == ticket["authorization_id"]
                and msg["order_id"] == accepted["order_id"] and msg["sequence"] == seq
                and msg["status"] == status and msg["order_ref"] == row["order_id"]
                and msg["occurred_at"] == now
                and msg["contract_id"] == row["route"] and msg["binding"] == origin["binding"]
                and msg["attempt_id"] == row["consumption"]["consumed_by"]
                and msg["order_digest"] == row["issued"]["order_hash"]
                and msg["quote_digest"] == sha256(row["raw"].encode()).hexdigest()
                and msg["callback_id"] == digest([accepted["order_id"], seq]), "CALLBACK_MISMATCH")
    require(msg["execution_id"] == event["execution_id"] and msg["qty_delta"] == event["qty_delta"] == row["qty"]
            and msg["price_minor"] == event["price_minor"] == row["price_minor"]
            and event["currency"] == row["currency"], "FILL_MISMATCH")
    fill = {k: row[k] for k in ("strategy", "route", "currency", "order_id", "execution_id",
                               "qty", "price_minor", "fee_minor")}
    return dict(fill, at=msg["occurred_at"])
