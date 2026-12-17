"""One trusted local source, one serial history per stock, one execution namespace."""

from copy import deepcopy
from dataclasses import asdict, dataclass, field, replace
from threading import RLock
from uuid import uuid4

from backend.data.outbox import digest
from backend.oms.market import identifier, positive
from backend.oms.proof import Acceptance, JournalHead, Terminal
from backend.simulator.proof import Snapshot, record

from .evidence import DOMAIN, require
from .gateway import Gateway
from .handoff import Binding, Handoff, check_handoff, mark


@dataclass
class _Journal:
    gateway: Gateway
    proof: Handoff
    accepted: Acceptance | None
    records: list
    events: list
    online: bool
    fills: dict = field(default_factory=dict)
    status: str = "OPEN"
    pending: bool = False
    revision: int = 0
    current: bool = False

    def stage(self):
        """Share only immutable inputs and previously committed rows."""
        return replace(self, gateway=self.gateway._stage(), records=self.records.copy(),
                       events=self.events.copy(), fills=self.fills.copy())

    def append(self, kind, identity, content):
        self.records.append(record(len(self.records) + 1, kind, identity, content))
        self.current = False

    def streams(self):
        a = self.accepted
        route = a.ticket["route"]
        fills = list(self.fills.values())
        shares = sum(f["qty_delta"] for f in fills)
        spent = sum(f["price_minor"] * f["qty_delta"] for f in fills)
        approval = self.proof.observation.approval
        order = dict(order_id=a.order_id, ref=a.ticket["ref"], status=self.status,
                     cumulative=shares, leaves=self.proof.origin["qty"] - shares)
        return dict(outcomes=[asdict(a)], orders=[order], fills=fills, corrections=[],
                    positions=[[route, shares]], balances=[[approval.currency, approval.cash_minor - spent]],
                    unsettled=[[approval.currency, 0]])

    def snapshot(self):
        ticket = self.accepted.ticket
        w = len(self.records)
        context = dict(version=2, generation=ticket["generation"], ticket=ticket,
                       revision=self.revision, barrier=w, watermark=w, prefix=digest(self.records))
        pages = [dict(context, stream=name, rows=rows, index=0, next=None)
                 for name, rows in self.streams().items()]
        return Snapshot(dict(context, hashes=[digest(p) for p in pages]), pages, self.records)


class Source:
    """Only the trusted coordinator holds this capability. No business input installs a reader."""

    def __init__(self, generation, bindings, read, clock):
        require(identifier(generation) and callable(read) and callable(clock), "CONFIG_UNSAFE")
        self._bindings = {}
        routes, keys = set(), set()
        for b in bindings:
            require(type(b) is Binding, "CONFIG_UNSAFE")
            b.check()
            require(b.order.ref not in self._bindings and b.order.route not in routes
                    and b.request.key not in keys, "AMBIGUOUS_BINDING")
            self._bindings[b.order.ref] = deepcopy(b)
            routes.add(b.order.route)
            keys.add(b.request.key)
        require(routes, "NO_BINDINGS")
        self._instance, self._generation = str(uuid4()), generation
        self._read, self._clock = read, clock
        self._lock = RLock()
        self._journals = {}
        self._attempted = set()
        self._counts = {ref: dict(calls=0, guards=0, submissions=0, acceptances=0, fills=0,
                                  lookups=0, terminal_reads=0, barriers=0) for ref in self._bindings}

    @property
    def lock(self):
        return self._lock

    @property
    def instance_id(self):
        return self._instance

    @property
    def generation(self):
        return self._generation

    def counts(self):
        with self.lock:
            return deepcopy(self._counts)

    def _bound(self, ref):
        require(identifier(ref) and ref in self._bindings, "REF_MISMATCH")
        return self._bindings[ref]

    def _get(self, ref, *, offline=False):
        self._bound(ref)
        j = self._journals[ref]
        if not offline and not j.online:
            raise ConnectionError("DISCONNECTED")
        return j

    def terminal(self, ref):
        with self.lock:
            self._bound(ref)
            self._counts[ref]["terminal_reads"] += 1
            j = self._journals.get(ref)
            scope = self.instance_id, self.generation, ref
            if j is None:
                return Terminal(*scope, (), (), (), ())
            j = self._get(ref)
            a = j.accepted
            return Terminal(*scope, (deepcopy(a) if a else j.events[0],),
                            tuple(row["position"] for row in j.records),
                            (a.order_id,) if a else (), ((ref, a.order_id),) if a else ())

    def _unique(self, proof):
        for j in self._journals.values():
            old, new = j.proof.grant, proof.grant
            require(old.attempt_id != new.attempt_id and old.authorization_id != new.authorization_id
                    and old.reservation_id != new.reservation_id
                    and j.proof.observation.approval.decision_id != proof.observation.approval.decision_id,
                    "AUTHORITY_REUSED")

    def submit(self, ticket, guard):
        with self.lock:
            require(type(ticket) is dict and ticket.get("instance") == self.instance_id
                    and ticket.get("generation") == self.generation, "SOURCE_CHANGED")
            ref = ticket.get("ref")
            b = self._bound(ref)
            require((ticket.get("environment"), ticket.get("account_id")) == DOMAIN
                    and ticket.get("route") == b.config.route and ticket.get("intent_id") == ref,
                    "SCOPE_MISMATCH")
            counts = self._counts[ref]
            counts["calls"] += 1
            require(ref not in self._attempted, "ALREADY_ATTEMPTED")
            self._attempted.add(ref)
            original = deepcopy(ticket)
            rows = []
            mark(rows, "BOUND", [DOMAIN, "LOCAL_SIM", self.instance_id, self.generation,
                                 ref, b.config.route, b.order.digest()])
            counts["guards"] += 1
            require(guard() is True, "H3_DENIED")
            proof = deepcopy(self._read(ref))
            check_handoff(b, original, proof, self._clock(ref), rows)
            require(digest(ticket) == digest(original), "TICKET_CHANGED")
            self._unique(proof)

            # The gateway is private to this journal. Transport loss happens AFTER publication.
            def resolve(session):
                if session is self:
                    return (*DOMAIN, b.config.route, proof.grant.owner,
                            frozenset(("submit", "read", "control", "cancel")))

            rejected = b.fault == "REJECT"
            gateway = Gateway(b.config, b.order, proof.grant, proof.review, resolve,
                              fault="REJECT" if rejected else None)
            gateway.preflight(self, b.order)
            accepted = None
            if not rejected:
                accepted = Acceptance(original, proof.grant.digest(), len(rows) + 1)
                require(accepted.position == 7, "INVALID_PREFIX")
                rows.append(record(accepted.position, "ACCEPTED", ref, asdict(accepted)))
            counts["submissions"] += 1
            raw = gateway.submit(self, b.order)
            online = b.fault != "LOSE_ACK"
            self._journals[ref] = _Journal(gateway, proof, accepted, rows, [raw], online)
            if rejected:
                raise ValueError("SIM_REJECT")
            counts["acceptances"] += 1
            if not online:
                raise TimeoutError("ACK_LOST")
            return deepcopy(accepted)

    def reconnect(self, ref):
        with self.lock:
            self._get(ref, offline=True).online = True

    def replay(self, ref, sequences):
        with self.lock:
            return self._get(ref).gateway.replay(self, ref, sequences)

    def lookup(self, ref):
        with self.lock:
            self._bound(ref)
            self._counts[ref]["lookups"] += 1
            if ref not in self._journals:
                return None
            return deepcopy(self._get(ref).accepted)

    def match(self, ref, execution_id, qty, price_minor):
        with self.lock:
            j = self._get(ref, offline=True)
            a = j.accepted
            require(a is not None and identifier(execution_id), "EXECUTION_INVALID")
            # Never qualify X by contract, route or order. SIM-02 checks exact replay economics.
            for other in self._journals.values():
                require(other is j or execution_id not in other.fills, "EXECUTION_CONFLICT")
            j = j.stage()
            raw = j.gateway.match(self, ref, execution_id, qty, price_minor)
            if execution_id not in j.fills:
                fill = dict(ticket=a.ticket, order_id=a.order_id, execution_id=execution_id,
                            position=len(j.records) + 1, side="BUY", unit="SHARE",
                            currency=j.proof.observation.approval.currency, price_minor=price_minor,
                            qty_delta=qty, fee_minor=0)
                j.append("MATCH", execution_id, fill)
                j.fills[execution_id] = fill
                j.events.append(raw)
                if sum(f["qty_delta"] for f in j.fills.values()) == j.proof.origin["qty"]:
                    j.status, j.pending = "FILLED", False
                    j.append("STATUS", a.order_id, j.status)
                self._journals[ref] = j
                self._counts[ref]["fills"] += 1
            return raw

    def cancel(self, ref):
        with self.lock:
            j = self._get(ref).stage()
            raw = j.gateway.cancel(self, ref)
            if not j.pending:
                j.pending, j.current = True, False
                j.events.append(raw)
                self._journals[ref] = j
            return raw

    def confirm_cancel(self, ref):
        with self.lock:
            j = self._get(ref, offline=True).stage()
            raw = j.gateway.confirm_cancel(self, ref)
            if j.pending:
                j.pending, j.status = False, "CANCELLED"
                j.events.append(raw)
                j.append("STATUS", j.accepted.order_id, j.status)
                self._journals[ref] = j
            return raw

    def verify(self, ref, callback):
        with self.lock:
            j = self._get(ref)
            try:
                if type(callback) is not dict or set(callback) != {"event_id", "report_id", "fill"}:
                    return False
                fill = callback["fill"]
                return (identifier(callback["event_id"]) and identifier(callback["report_id"])
                        and digest(fill) == digest(j.fills[fill["execution_id"]]))
            except (TypeError, KeyError, ValueError):
                return False

    def head(self, ref):
        with self.lock:
            rows = self._get(ref).records
            return JournalHead(self.instance_id, self.generation, ref, len(rows), digest(rows))

    def query(self, ref, revision):
        with self.lock:
            j = self._get(ref)
            require(j.accepted and positive(revision) and revision >= j.revision, "INVALID_BARRIER")
            j.append("BARRIER", ref, revision)
            j.revision, j.current = revision, True
            self._counts[ref]["barriers"] += 1
            return deepcopy(j.snapshot())

    def complete(self, ref, cut, revision):
        with self.lock:
            j = self._get(ref)
            try:
                return (j.current and type(cut) is Snapshot and positive(revision)
                        and revision == j.revision and digest(asdict(cut)) == digest(asdict(j.snapshot())))
            except (TypeError, ValueError):
                return False

    def evidence(self, ref):
        """Independent order read. Sequence numbers index events only, never records."""
        with self.lock:
            j = self._get(ref)
            return deepcopy(dict(version="1.0.0", scope=(*DOMAIN, "LOCAL_SIM"),
                                 instance=self.instance_id, generation=self.generation,
                                 order=self._bindings[ref].order, proof=j.proof, accepted=j.accepted,
                                 events=tuple(j.events), records=j.records, fills=j.fills,
                                 lost_ack=self._bindings[ref].fault == "LOSE_ACK",
                                 cancel_pending=j.pending))

    def account(self):
        """Atomic account projection. Require every configured order to have a current H7 cut."""
        with self.lock:
            require(len(self._bindings) == 2, "INCOMPLETE_ACCOUNT")
            cash, shares, reserved, orders, executions = {}, {}, {}, {}, {}
            for ref, binding in self._bindings.items():
                require(ref in self._journals, "INCOMPLETE_ACCOUNT")
                j = self._get(ref)
                require(j.current and j.accepted is not None, "INCOMPLETE_ACCOUNT")
                streams = j.streams()
                order = streams["orders"][0]
                currency, cash_minor = streams["balances"][0]
                cash[currency] = cash_minor
                shares[binding.order.route] = order["cumulative"]
                reserved[currency] = order["leaves"] * binding.order.price_minor if j.status == "OPEN" else 0
                orders[ref] = dict(order, cancel_pending=j.pending, head=asdict(self.head(ref)),
                                   manifest=j.snapshot().manifest)
                for key, fill in j.fills.items():
                    require(key not in executions, "EXECUTION_CONFLICT")
                    executions[key] = fill
            return deepcopy(dict(version="1.0.0", scope=(*DOMAIN, "LOCAL_SIM"), instance=self.instance_id,
                                 generation=self.generation, cash=cash, shares=shares, reserved=reserved,
                                 orders=orders, executions=executions))

    def complete_account(self, cut):
        with self.lock:
            try:
                return type(cut) is dict and digest(cut) == digest(self.account())
            except (KeyError, ValueError, TypeError, ConnectionError):
                return False
