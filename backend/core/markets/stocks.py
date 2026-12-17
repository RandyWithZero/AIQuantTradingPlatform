"""Two fixed accepted BUYs. Pure projection of the ordered simulator journal."""

from dataclasses import dataclass, field
from hashlib import sha256

from backend.data.market_quotes import screen

from .samples import decode, encode, example, identifier, positive


@dataclass(frozen=True)
class Order:
    route: str
    currency: str
    quantity: int
    limit: int
    lot: int
    tick: int
    quote_hash: str
    reference: str

    def binding(self):
        return dict(environment="SIMULATOR", account_id="A", contract_id=self.route,
                    currency=self.currency, side="BUY", qty_unit="SHARE",
                    intent_id="I-" + self.route, client_order_ref="I-" + self.route,
                    decision_id="D-" + self.route, order_id="O-" + self.route,
                    reference=self.reference, quote_hash=self.quote_hash)

    def acceptance(self):
        return dict(**self.binding(), source="LOCAL_SIM", authorization_id="A-" + self.route,
                    reservation_id="R-" + self.route, attempt_id="T-" + self.route,
                    qty=self.quantity, limit_minor=self.limit, consumed=True, mapped=True,
                    outcome="ACCEPTED")


def _order(route, bid, ask):
    snapshot = example(route)
    at = snapshot["as_of"]
    raw = encode(dict(snapshot=snapshot, snapshot_id="Q-" + route, license="SYNTHETIC_ONLY",
                      adjustment_version="raw-v1", delayed=False, received_at=at,
                      available_at=at, bid_minor=bid, ask_minor=ask))
    quote = screen(route, at, raw)
    if quote.contract_status != "CONTRACT_VALID" or snapshot["side"] != "BUY":
        raise RuntimeError("INVALID_PLAN")
    rule = snapshot["binding"]
    return Order(route, quote.currency, snapshot["qty"], snapshot["price_minor"],
                 rule["lot_size"], rule["tick_minor"], sha256(raw).hexdigest(),
                 snapshot["stages"]["ExecutionReport"])


def plan():
    return {"US-S": _order("US-S", 999, 1000), "HK-S": _order("HK-S", 1995, 2000)}


@dataclass
class Book:
    orders: dict = field(default_factory=plan)
    cash: dict = field(default_factory=lambda: {"USD": 100_000, "HKD": 1_000_000})
    shares: dict = field(default_factory=lambda: {"US-S": 0, "HK-S": 0})
    cancelled: set = field(default_factory=set)
    events: dict = field(default_factory=dict)
    reports: dict = field(default_factory=dict)
    fills: dict = field(default_factory=dict)
    snapshots: dict = field(default_factory=dict)
    frozen: str | None = None

    def reserved(self):
        return {o.currency: (0 if key in self.cancelled else
                             (o.quantity - self.shares[key]) * o.limit)
                for key, o in self.orders.items()}

    def balances(self):
        held = self.reserved()
        return dict(cash=self.cash.copy(), shares=self.shares.copy(), reserved=held,
                    available={k: v - held[k] for k, v in self.cash.items()},
                    fx_as_of=None, total_value=None)

    def apply(self, route, source, proof, raw):
        if self.frozen:
            raise RuntimeError("FROZEN")
        before = self.balances()
        try:
            if route not in self.orders:
                raise ValueError("ROUTE_MISMATCH")
            order = self.orders[route]
            if source not in ("LOCAL_SIM", "VERIFIED_SNAPSHOT"):
                raise ValueError("SOURCE_UNTRUSTED")
            if not proof:
                raise ValueError("MISSING_ACCEPTANCE")
            if encode(decode(proof)) != encode(order.acceptance()):
                raise ValueError("ACCEPTANCE_MISMATCH")
            doc = decode(raw)
            binding = order.binding()
            if any(doc.get(k) != v for k, v in binding.items()):
                raise ValueError("BINDING_MISMATCH")
            body = {k: v for k, v in doc.items() if k not in binding}
            if source == "VERIFIED_SNAPSHOT":
                result = self._check(order, body)
            else:
                result = self._report(order, doc, body)
        except ValueError as exc:
            self.frozen = str(exc)
            result = dict(code=self.frozen)
        return dict(**result, before=before, after=self.balances())

    def _report(self, order, doc, body):
        event = body.get("event_id")
        report = body.get("report_id")
        if not identifier(event) or not identifier(report) or not positive(body.get("sequence")):
            raise ValueError("REPORT_INVALID")
        message = {k: v for k, v in doc.items() if k not in ("sequence", "event_id")}
        if event in self.events and self.events[event] != encode(doc):
            raise ValueError("EVENT_CONFLICT")
        if report in self.reports and self.reports[report] != encode(message):
            raise ValueError("REPORT_CONFLICT")
        common = {"event_id", "report_id", "sequence", "kind"}
        if body.get("kind") == "CANCELLED" and set(body) == common:
            result = dict(code="STATUS")
        elif body.get("kind") == "CORRECTION":
            raise ValueError("CORRECTION_REVIEW")
        elif body.get("kind") == "FILL" and set(body) == common | {
            "execution_id", "qty_delta", "price_minor", "fee_minor"
        }:
            result = self._fill(order, body)
        else:
            raise ValueError("REPORT_INVALID")
        self.events[event] = encode(doc)
        self.reports[report] = encode(message)
        return result

    def _fill(self, order, body):
        key, ccy = order.route, order.currency
        execution = body["execution_id"]
        qty, price = body["qty_delta"], body["price_minor"]
        if not identifier(execution) or not positive(qty) or not positive(price):
            raise ValueError("FILL_INVALID")
        if type(body["fee_minor"]) is not int or body["fee_minor"] != 0:
            raise ValueError("FEE_UNSUPPORTED")
        # The domain and fill source are constant. The route is economic content,
        # never a way to reuse an execution ID in the other currency.
        terms = dict(contract_id=key, qty_delta=qty, price_minor=price)
        if execution in self.fills:
            if self.fills[execution] != terms:
                raise ValueError("EXECUTION_CONFLICT")
            return dict(code="DUPLICATE")
        if key in self.cancelled:
            raise ValueError("LATE_FILL")
        if qty % order.lot or qty + self.shares[key] > order.quantity:
            raise ValueError("QUANTITY_INVALID")
        if price % order.tick or price > order.limit:
            raise ValueError("PRICE_INVALID")
        amount = price * qty
        self.shares[key] += qty
        self.cash[ccy] -= amount
        self.fills[execution] = terms
        return dict(code="BOOKED", execution_id=execution, currency=ccy,
                    debit_cost=amount, credit_cash=amount, qty_delta=qty)

    def _check(self, order, body):
        # Separate adapter boundary: an independently verified whole-account cut.
        # A callback, an empty lookup or a status alone cannot release anything.
        key = order.route
        if set(body) != {"snapshot_id", "executions", "cash", "shares", "reserved",
                         "status", "reservation_id"} or not identifier(body["snapshot_id"]):
            raise ValueError("SNAPSHOT_INVALID")
        if body["reservation_id"] != "R-" + key:
            raise ValueError("RESERVATION_MISMATCH")
        snapshot_id = body["snapshot_id"]
        content = encode(body)
        if snapshot_id in self.snapshots:
            if content != self.snapshots[snapshot_id]:
                raise ValueError("SNAPSHOT_CONFLICT")
            return dict(code="SNAPSHOT_REPLAY")
        cancel = body["status"] == "CANCELLED"
        filled = self.shares[key] == order.quantity
        if ((cancel and filled) or (not cancel and (
                key in self.cancelled or body["status"] != ("FILLED" if filled else "OPEN")))):
            raise ValueError("STATUS_MISMATCH")
        held = self.reserved()
        release = held[order.currency] if cancel else 0
        held[order.currency] -= release
        for name, expected in (("executions", self.fills), ("cash", self.cash),
                               ("shares", self.shares), ("reserved", held)):
            if encode(body[name]) != encode(expected):
                raise ValueError(name.upper() + "_MISMATCH")
        self.snapshots[snapshot_id] = content
        if release:
            self.cancelled.add(key)
            return dict(code="RELEASE", reservation_id=body["reservation_id"],
                        currency=order.currency, released=release)
        return dict(code="MATCH")
