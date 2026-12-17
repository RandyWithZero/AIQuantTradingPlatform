"""ADR 0004. One trusted lab owns a single issuer, journal and PostgreSQL account."""

from contextlib import ExitStack, contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass

from backend.data.outbox import SCOPE, digest
from backend.risk.markets.issuance import Clearance, Issuance, Locked, Source as Identity, Submission
from backend.risk.markets.issuer import StockIssuer
from backend.simulator.markets.evidence import Config, STOCKS
from backend.simulator.markets.handoff import Binding, Handoff, check_handoff, mark
from backend.simulator.markets.journal import Source

from . import store
from .market import require
from .stock import Orders, _BAD, _paired, _release, _ticket


@dataclass
class _Stage:
    tx: store.Locked
    route: str
    read: object
    source: dict
    issued: Issuance | None = None
    fence: object = None
    ticket: dict | None = None
    call: Clearance | None = None
    guard: Clearance | None = None


def _identity(source):
    return Identity("LOCAL_SIM", source.instance_id, source.generation)


def _book(account):
    """Caller holds the account lock. Count each outstanding reservation only once."""
    for route in STOCKS:
        tx = store.order_view(account, route)
        issued = tx.get("issuance")
        if issued is None:
            require(tx.get("origin") is None and tx.state["reserved"] == 0, "ISSUANCE_MISSING")
            continue
        require(_paired(tx) and issued["original_hash"] == digest(tx.get("origin"))
                and issued["source"] == account.state["source"]
                and issued["route"] == route, "ISSUANCE_MISMATCH")
        yield issued["key"], issued["hold"]["intent_id"], digest(issued), tx.state["reserved"]


def evidence(db):
    """Detached, committed snapshot. No source lookup, audit append or permission."""
    store._idle(db)
    with db.transaction():
        account = store.committed(db)
        orders = {}
        for route in STOCKS:
            tx = store.order_view(account, route)
            orders[route] = dict(state=tx.state, facts=tx.facts)
        audit = db.execute("SELECT * FROM oms_audit ORDER BY seq").fetchall()
        return dict(version="1.0.0", scope=SCOPE, source=account.state["source"],
                    revision=account.revision, orders=orders, audit=audit)


class Account:
    """Bind both complete synthetic submissions before T1. Inputs cannot supply clearances."""

    def __init__(self, generation, submissions, clock, *, fault=None):
        require(len(submissions) == 2 and all(type(s) is Submission for s in submissions),
                "SUBMISSIONS_REQUIRED")
        self._inputs = {s.request.route: s for s in submissions}
        require(set(self._inputs) == set(STOCKS), "ROUTE_MISMATCH")
        bindings = [Binding(Config(*SCOPE, False, False, route), s.order, s.request, fault)
                    for route, s in self._inputs.items()]
        self._bindings = {b.config.route: b for b in bindings}
        self._clock = clock
        self._active = ContextVar("oms_stage")
        self.source = Source(generation, bindings, self._handoff, clock)
        self._identity = _identity(self.source)
        self.issuer = StockIssuer(self._read, self._ledger)

    def initialize(self, db):
        store.initialize(db, source=asdict(self._identity))

    def open(self, db, route, read, reconnect):
        """One idle connection per consumer. read authenticates this consumer independently."""
        return _Orders(self, db, route, read, reconnect)

    def _read(self, stage, route):
        active = self._active.get()
        require(active.route == route, "ROUTE_MISMATCH")
        return active.read(stage, route)

    def _ledger(self, stage, route, key, ref):
        active = self._active.get()
        account = store.committed(active.tx.db)
        tx = store.order_view(account, route)
        require(account.revision == active.tx.revision and route == active.route
                and account.state["source"] == asdict(_identity(self.source)), "SOURCE_CHANGED")
        rows = list(_book(account))
        ticket = grant = terminal = None
        if stage != "T1":
            terminal = self.source.terminal(ref)
            require(_paired(tx) and tx.state["lease"] == asdict(active.fence.lease)
                    and tx.state["status"] == active.fence.state
                    and tx.state["reserved"] == tx.get("origin")["approval"]["amount_minor"]
                    and not tx.state["frozen"] and tx.state["since"] is None,
                    "UNSAFE_HISTORY")
        if stage in ("CALL", "H3"):
            ticket = digest(_ticket(tx))
            if stage == "H3":
                require(digest(active.ticket) == ticket, "TICKET_MISMATCH")
                grant = active.call.grant
        return Locked(SCOPE, True, True, self._clock(ref), self._identity,
                      tuple(h for k, _, h, _ in rows if k == key),
                      tuple(h for _, i, h, _ in rows if i == ref),
                      tuple((h, amount) for _, _, h, amount in rows),
                      active.fence, terminal, ticket, grant)

    def _handoff(self, ref):
        """Bridge invokes this inside the acceptance lock after the independent guard."""
        active = self._active.get()
        account = store.committed(active.tx.db)
        tx = store.order_view(account, active.route)
        ticket = _ticket(tx)
        require(ticket["ref"] == ref and digest(ticket) == digest(active.ticket)
                and account.revision == active.tx.revision, "TICKET_MISMATCH")
        issued = tx.get("issuance")
        hashes = dict(quote=issued["quote_hash"], risk=issued["request_hash"],
                      oms=issued["approval"]["intent_hash"], order=issued["order_hash"])
        return Handoff(tx.get("origin"), tx.get("work"), tx.get("attempt"), tx.get("consumption"),
                       tx.state, active.guard.observation, hashes, active.call.grant, active.guard.review)

    def release(self, db, route):
        """Only a current two-order cut can release a cancelled remainder."""
        require(route in STOCKS, "ROUTE_MISMATCH")
        with ExitStack() as stack, store.locked(db, route + "/RELEASE") as account:
            if account is None:
                return "HISTORY_DAMAGED"
            stack.enter_context(self.source.lock)
            tx = store.order_view(account, route)
            if tx.get("release"):
                return account.outcome("REPLAY")
            try:
                require(account.state["source"] == asdict(_identity(self.source)), "SOURCE_CHANGED")
                cut = self.source.account()
                _verify_account(account, cut)
                require(self.source.complete_account(cut) is True, "STALE_ACCOUNT")
                require(tx.state["status"] == "CANCELLED" and tx.state["reserved"] > 0,
                        "NOT_CANCELLED")
            except _BAD:
                return account.outcome("RETAINED")
            tx.add("account_cut", cut)
            _release(tx, tx.state["reserved"], "CANCELLED", tx.state["watermark"])
            tx.outcome("RELEASED")
            store.merge_order(account, route, tx)
            return tx.result


def _verify_account(account, cut):
    source = account.state["source"]
    require(cut["scope"] == (*SCOPE, source["name"]) and cut["instance"] == source["instance"]
            and cut["generation"] == source["generation"] and len(cut["orders"]) == 2,
            "SOURCE_CHANGED")
    executions = {}
    for route in STOCKS:
        tx = store.order_view(account, route)
        ref = tx.get("work")["ref"]
        item = cut["orders"][ref]
        manifest = tx.get("confirmation", str(tx.state["watermark"]))["manifest"]
        currency = tx.get("origin")["approval"]["currency"]
        fills = tx.facts.get("fill", {})
        spent = sum(f["price_minor"] * f["qty_delta"] for f in fills.values())
        shares = sum(f["qty_delta"] for f in fills.values())
        require(tx.state["status"] == item["status"] and item["status"] in ("FILLED", "CANCELLED")
                and item["cancel_pending"] is False and tx.state["since"] is None
                and item["ref"] == ref and item["cumulative"] == shares
                and item["leaves"] == tx.get("origin")["qty"] - shares
                and all(d["revision"] < manifest["revision"] for d in tx.facts.get("delivery", {}).values())
                and item["order_id"] == tx.get("mapping")["order_id"]
                and digest(item["manifest"]) == digest(manifest)
                and item["head"]["prefix"] == manifest["prefix"]
                and cut["shares"][route] == shares
                and cut["cash"][currency] == tx.get("origin")["approval"]["cash_minor"] - spent
                and cut["reserved"][currency] == 0
                and not executions.keys() & fills.keys(), "ACCOUNT_MISMATCH")
        executions.update(fills)
    require(digest(executions) == digest(cut["executions"]), "EXECUTION_CONFLICT")


class _Orders(Orders):
    _preflight = Orders._preflight | {"issuance", "submission", "risk", "call"}

    def __init__(self, account, db, route, read, reconnect):
        self._account, self._route, self._read = account, route, read
        self._sub = account._inputs[route]
        super().__init__(db, self._observe, account.source,
                         lambda: account._clock(self._sub.order.ref), reconnect)

    @contextmanager
    def _locked(self, db, action):
        lab, route = self._account, self._route
        with ExitStack() as stack, store.locked(db, route + "/" + action) as account:
            if account is None:
                yield None
                return
            tx = store.order_view(account, route)
            if action in ("T1", "T2", "CALL"):
                stack.enter_context(lab.source.lock)
            active = _Stage(tx, route, self._read, account.state["source"])
            token = lab._active.set(active)
            try:
                yield tx
            finally:
                lab._active.reset(token)
            store.merge_order(account, route, tx)

    def _check_source(self, tx):
        super()._check_source(tx)
        active = self._account._active.get()
        require(active.source == asdict(_identity(self.source)), "SOURCE_CHANGED")

    def _record_origin(self, tx, original):
        issued = self._account._active.get().issued
        require(issued.original_hash == digest(original), "ISSUANCE_MISMATCH")
        super()._record_origin(tx, original)
        tx.add("issuance", asdict(issued))
        risk = self._sub.risk
        tx.add("submission", dict(risk=dict(asdict(risk), raw=risk.raw.decode()),
                                  order=dict(asdict(self._sub.order), raw=self._sub.order.raw.decode())))

    def _validate_input(self, request):
        super()._validate_input(request)
        require(request == self._sub.request, "INTENT_CONFLICT")

    def _observe(self, stage, fence, presented):
        lab = self._account
        active = lab._active.get()
        active.fence = fence
        tx = active.tx
        require(lab.source is self.source and _identity(self.source) == lab._identity, "SOURCE_CHANGED")
        result = lab.issuer.check(stage, self._route, self._sub, presented)
        tx.add("risk", asdict(result.audit), f"{tx.revision + 1}/{stage}")
        clearance = result.clearance
        require(clearance is not None, result.audit.primary)
        issued = result.issued
        require(clearance.observation.now == self.clock(), "CLOCK_UNTRUSTED")
        if stage == "T1":
            require(result.audit.primary == "SIM_ISSUED", "ISSUANCE_MISSING")
            active.issued = issued
        else:
            require(issued.digest() == digest(tx.get("issuance")), "ISSUANCE_MISMATCH")
        if stage == "CALL":
            active.call = clearance
            tx.add("call", dict(ticket=_ticket(tx), clearance=asdict(clearance)))
        if stage == "H3":
            require(active.call.grant == clearance.grant, "GRANT_INVALID")
            active.guard = clearance
            tx.add("guard", asdict(clearance))
        return clearance.observation

    def _submit(self, ticket, guard):
        self._account._active.get().ticket = ticket
        result = super()._submit(ticket, guard)
        grant = self._account._active.get().call.grant
        require(result.order_id == grant.digest(), "GRANT_MISMATCH")
        return result

    def _verify_source(self, tx, accepted, cut, fills, before, after):
        ref = accepted["ticket"]["ref"]
        original = self.source.evidence(ref)
        proof = original["proof"]
        require(original["scope"] == (*SCOPE, "LOCAL_SIM")
                and original["instance"] == self._instance
                and original["generation"] == accepted["ticket"]["generation"]
                and digest(asdict(original["accepted"])) == digest(accepted)
                and original["order"].digest() == tx.get("issuance")["order_hash"]
                and proof.grant.digest() == accepted["order_id"]
                and digest(proof.origin) == digest(tx.get("origin"))
                and digest(proof.work) == digest(tx.get("work"))
                and digest(proof.attempt) == digest(tx.get("attempt"))
                and digest(proof.consumption) == digest(tx.get("consumption"))
                and digest(original["records"]) == digest(cut.records)
                and digest(original["fills"]) == digest(fills), "SOURCE_MISMATCH")
        # Verify the actual six markers against the independent, retained H3 read.
        expected = []
        binding = self._account._bindings[self._route]
        mark(expected, "BOUND", [SCOPE, "LOCAL_SIM", self._instance, original["generation"],
                                 ref, self._route, binding.order.digest()])
        check_handoff(binding, accepted["ticket"], proof, proof.review.now, expected)
        events = original["events"]
        require(expected == cut.records[:6] and events
                and events == self.source.replay(ref, tuple(range(1, len(events) + 1))),
                "SOURCE_MISMATCH")
        self._check_source(tx)
        account = store.committed(tx.db)
        for key, fill in fills.items():
            prior = account.get("fill", key)
            require(prior is None or digest(prior) == digest(fill), "EXECUTION_CONFLICT")
        # Source originals survive a rolled-back CALL. Preserve their provenance.
        tx.add("source", dict(before=asdict(before), after=asdict(after), proof=asdict(proof),
                              events=[e.decode() for e in events],
                              lost_ack=original["lost_ack"]), str(cut.watermark))

    def _settle(self, tx, status, remainder, watermark):
        if not tx.get("release"):
            tx.state["reserved"] = remainder
