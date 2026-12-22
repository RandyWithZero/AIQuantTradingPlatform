"""One isolated PostgreSQL ledger for the two original simulator orders."""

from contextlib import ExitStack, contextmanager
from hashlib import sha256

from psycopg import InterfaceError, OperationalError
from psycopg.types.json import Jsonb

from backend.data.outbox import SCOPE, digest
from backend.oms import store
from backend.oms.market import identifier, require
from backend.simulator.markets.evidence import STOCKS

from .journal import _authorize
from .originals import opening, reconcile, report, same, verify_consumptions
from .samples import decode


_OPTIONS = ("US-C", "US-P", "HK-C", "HK-P")
_DDL = """
CREATE TABLE booking_control (
    singleton boolean PRIMARY KEY CHECK(singleton), orders jsonb NOT NULL,
    received int NOT NULL, applied int NOT NULL CHECK(applied BETWEEN 0 AND received),
    chain text NOT NULL, seal text NOT NULL, frozen text
);
CREATE TABLE booking_inbox (
    n int PRIMARY KEY, route text NOT NULL, channel text NOT NULL,
    event_id text NOT NULL, report_id text NOT NULL, proof bytea, raw bytea NOT NULL
);
CREATE TABLE booking_audit (n int PRIMARY KEY REFERENCES booking_inbox, receipt jsonb NOT NULL);
CREATE TABLE booking_entry (
    execution_id text PRIMARY KEY, n int UNIQUE NOT NULL REFERENCES booking_audit,
    fill jsonb NOT NULL, currency text NOT NULL,
    debit bigint NOT NULL CHECK(debit>0), credit bigint NOT NULL CHECK(credit=debit)
);
CREATE TABLE booking_release (
    reservation_id text PRIMARY KEY, n int UNIQUE NOT NULL REFERENCES booking_audit,
    amount bigint NOT NULL CHECK(amount>0)
);
CREATE TABLE booking_position (route text PRIMARY KEY, qty bigint NOT NULL CHECK(qty>=0));
CREATE TABLE booking_funds (
    currency text PRIMARY KEY, cash bigint NOT NULL, held bigint NOT NULL CHECK(held BETWEEN 0 AND cash)
);
CREATE TABLE booking_rejection (
    n bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, route text NOT NULL,
    event_id text NOT NULL, report_id text NOT NULL, raw bytea NOT NULL
);
CREATE FUNCTION booking_count() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM nextval(TG_ARGV[0]::regclass);
    IF TG_TABLE_NAME = 'booking_position' THEN
        IF TG_OP <> 'INSERT' THEN
            PERFORM nextval(('booking_' || replace(lower(OLD.route), '-', '_') || '_count')::regclass);
        END IF;
        IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND OLD.route IS DISTINCT FROM NEW.route) THEN
            PERFORM nextval(('booking_' || replace(lower(NEW.route), '-', '_') || '_count')::regclass);
        END IF;
    ELSIF TG_TABLE_NAME = 'booking_funds' THEN
        IF TG_OP <> 'INSERT' THEN
            PERFORM nextval(('booking_' || lower(OLD.currency) || '_count')::regclass);
        END IF;
        IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND OLD.currency IS DISTINCT FROM NEW.currency) THEN
            PERFORM nextval(('booking_' || lower(NEW.currency) || '_count')::regclass);
        END IF;
    END IF;
    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
    RETURN NEW;
END $$;
"""
# Sequences survive transaction rollback. Row triggers count even a write later undone.
_TABLES = ("entry", "release", "position", "funds", "rejection", "inbox", "audit", "control")
_COUNTERS = ("post", "release_call", "usd", "hkd", "us_s", "hk_s", "us_c", "hk_c", "us_p", "hk_p") + _TABLES


def _count(db, name):
    db.execute("SELECT nextval(%s::regclass)", ("booking_" + name + "_count",))


def _counts(db):
    return {name: db.execute(f"SELECT CASE WHEN is_called THEN last_value ELSE 0 END "
                             f"FROM booking_{name}_count").fetchone()[0] for name in _COUNTERS}


def _balances(orders, fills, released):
    cash, shares, held = {}, {}, {}
    for route, order in orders.items():
        origin = order["origin"]
        approval = origin["approval"]
        ccy = approval["currency"]
        cash[ccy] = approval["cash_minor"]
        shares[route] = 0
        for fill in fills.values():
            if fill["ticket"]["route"] == route:
                shares[route] += fill["qty_delta"]
                cash[ccy] -= fill["price_minor"] * fill["qty_delta"]
        held[ccy] = 0 if route in released else (origin["qty"] - shares[route]) * origin["limit"]
        require(0 <= held[ccy] <= cash[ccy], "ACCOUNT_MISMATCH")
    return dict(cash=cash, shares=shares, reserved=held,
                available={c: cash[c] - held[c] for c in cash}, fx_as_of=None, total_value=None)


def _link(chain, row):
    n, route, channel, event, key, proof, raw = row
    return digest([chain, n, route, channel, event, key,
                   None if proof is None else sha256(proof).hexdigest(), sha256(raw).hexdigest()])


def _check_delivery(raw, cut, currency):
    """Distinguish a local cash discrepancy from malformed or mixed evidence."""
    delivered = decode(raw)
    cash = delivered.get("cash")
    require(type(cash) is dict and type(cash.get(currency)) is int, "ACCOUNT_MISMATCH")
    # Check every other value and key before assigning the specific v49 code.
    expected = dict(cut, cash={**cut["cash"], currency: cash[currency]})
    same(delivered, expected, "ACCOUNT_MISMATCH")
    require(cash[currency] == cut["cash"][currency], "CASH_MISMATCH")


class _Ledger:
    """Rebuild the economic state from the committed FIFO, validating both projections."""

    def __init__(self, db, *, readonly=False):
        self.db = db
        lock = "" if readonly else " FOR UPDATE"
        row = db.execute("SELECT orders, received, applied, chain, seal, frozen "
                         "FROM booking_control" + lock).fetchone()
        require(row is not None, "ACCOUNT_MISSING")
        self.orders, self.received, self.applied, self.chain, self.seal, self.frozen = row
        self.inbox = db.execute("SELECT * FROM booking_inbox ORDER BY n").fetchall()
        self.audit = dict(db.execute("SELECT * FROM booking_audit"))
        self.identities = {}
        self.events, self.reports, self.fills, self.released = {}, {}, {}, {}
        self.balances = _balances(self.orders, {}, {})
        self._verify()

    def _verify(self):
        chain = seal = digest(self.orders)
        require(len(self.inbox) == self.received and len(self.audit) == self.applied, "HISTORY_INVALID")
        entries, releases = {}, {}
        frozen = None
        for n, row in enumerate(self.inbox, 1):
            require(row[0] == n, "HISTORY_INVALID")
            chain = _link(chain, row)
            if n > self.applied:
                continue
            a = self.audit[n]
            require(frozen is None and a["chain"] == chain and a["n"] == n, "HISTORY_INVALID")
            frozen = a["frozen"]
            same(self.balances, a["before"], "HISTORY_INVALID")
            seal = digest([seal, a])
            route, code = row[1], a["code"]
            if code == "BOOKED":
                f = a["evidence"]["fill"]
                x = f["execution_id"]
                require(x not in entries, "HISTORY_INVALID")
                self.fills[x] = f
                cost = f["qty_delta"] * f["price_minor"]
                entries[x] = (n, f, f["currency"], cost, cost)
            if code == "RELEASE":
                rid = self.orders[route]["origin"]["approval"]["reservation_id"]
                require(route not in self.released, "HISTORY_INVALID")
                self.released[route] = a["released"]
                releases[rid] = (n, a["released"])
            if code in ("BOOKED", "DUPLICATE", "STATUS"):
                self.identities[route] = a["evidence"]["ticket"]
                self.events[row[3]] = (row[4], row[6])
                self.reports[row[4]] = row[6]
            self.balances = _balances(self.orders, self.fills, self.released)
            same(self.balances, a["after"], "HISTORY_INVALID")
        require(chain == self.chain and seal == self.seal and self.frozen == frozen, "HISTORY_INVALID")
        for table, expected in (("entry", entries), ("release", releases)):
            same({k: v for k, *v in self.db.execute(f"SELECT * FROM booking_{table}")},
                 expected, "HISTORY_INVALID")
        b = self.balances
        self.positions = dict(self.db.execute("SELECT * FROM booking_position"))
        same(self.positions, dict(b["shares"], **dict.fromkeys(_OPTIONS, 0)), "POSITION_MISMATCH")
        same({c: (v, h) for c, v, h in self.db.execute("SELECT * FROM booking_funds")},
             {c: (v, b["reserved"][c]) for c, v in b["cash"].items()}, "CASH_MISMATCH")

    def _decide(self, row, account, lab):
        _, route, channel, event, key, proof, raw = row
        require(route in STOCKS, "ROUTE_MISMATCH")
        require(channel in ("LOCAL_SIM", "ACCOUNT"), "SOURCE_UNTRUSTED")
        same(opening(account, lab), self.orders, "ISSUANCE_MISMATCH")
        verify_consumptions(account, self.orders)
        if channel == "ACCOUNT":
            cut = reconcile(account, lab.source, self.balances, self.fills)
            _check_delivery(raw, cut, self.orders[route]["origin"]["approval"]["currency"])
            # The OMS may have released both already. Only a verified Core
            # receipt and its committed release row establish the local prefix.
            if all(o["status"] == "CANCELLED" for o in cut["orders"].values()):
                if route == "US-S" or "US-S" in self.released:
                    require("HK-S" in self.released, "RELEASE_ORDER")
            if route in self.released:
                require(store.order_view(account, route).get("release"), "RELEASE_MISSING")
                return dict(code="SNAPSHOT_REPLAY", cut=digest(cut))
            if all(o["status"] != "CANCELLED" for o in cut["orders"].values()):
                same(self.balances["reserved"], cut["reserved"], "RESERVATION_MISMATCH")
                return dict(code="MATCH", cut=digest(cut))
            require(all(o["status"] in ("FILLED", "CANCELLED") for o in cut["orders"].values()),
                    "NOT_TERMINAL")
            tx = store.order_view(account, route)
            release = tx.get("release")
            require(tx.state["status"] == "CANCELLED" and release, "RELEASE_MISSING")
            saved = tx.get("account_cut")
            for field in ("scope", "instance", "generation", "cash", "shares", "reserved", "executions"):
                same(saved[field], cut[field], "RELEASE_MISMATCH")
            require(saved["orders"].keys() == cut["orders"].keys(), "RELEASE_MISMATCH")
            for ref, old in saved["orders"].items():
                current = cut["orders"][ref]
                same({k: v for k, v in old.items() if k not in ("head", "manifest")},
                     {k: v for k, v in current.items() if k not in ("head", "manifest")},
                     "RELEASE_MISMATCH")
                original = store.order_view(account, current["manifest"]["ticket"]["route"])
                w = old["head"]["position"]
                same(original.get("confirmation", str(w))["manifest"], old["manifest"], "RELEASE_MISMATCH")
                same(original.get("source", str(w))["after"], old["head"], "RELEASE_MISMATCH")
            amount = self.balances["reserved"][tx.get("origin")["approval"]["currency"]]
            require(amount == release["amount_minor"] > 0, "RELEASE_MISMATCH")
            return dict(code="RELEASE", cut=digest(cut), released=amount,
                        reservation_id=release["reservation_id"])
        evidence = report(account, lab.source, route, proof, raw)
        fill = evidence["fill"]
        if fill and fill["execution_id"] in self.fills:
            same(self.fills[fill["execution_id"]], fill, "EXECUTION_CONFLICT")
        # Even a valid new confirmation cannot erase a previously booked suffix.
        same(self.identities.get(route, evidence["ticket"]), evidence["ticket"], "ATTEMPT_CHANGED")
        for x, prior in self.fills.items():
            same(account.get("fill", x), prior, "EXECUTION_HISTORY_CHANGED")
        require(self.events.get(event, (key, raw)) == (key, raw), "EVENT_CONFLICT")
        require(self.reports.get(key, raw) == raw, "REPORT_CONFLICT")
        if not fill:
            return dict(code="STATUS", evidence=evidence)
        if fill["execution_id"] in self.fills:
            return dict(code="DUPLICATE", evidence=evidence)
        require(route not in self.released, "LATE_FILL")
        return dict(code="BOOKED", evidence=evidence)

    def settle(self, lab, source, issuer, stack):
        if self.frozen or self.applied == self.received:
            return "FROZEN" if self.frozen else "IDLE"
        row = self.inbox[self.applied]
        n, route = row[:2]
        try:
            account = store.committed(self.db)
            require(lab.source is source and lab.issuer is issuer, "SOURCE_CHANGED")
            stack.enter_context(source.lock)
            result = self._decide(row, account, lab)
        except (ValueError, KeyError, AttributeError, TypeError, IndexError, ConnectionError,
                TimeoutError, RecursionError) as exc:
            self.frozen = str(exc) if type(exc) is ValueError and str(exc).isidentifier() else "PROOF_INVALID"
            result = dict(code=self.frozen)
        code = result["code"]
        before = self.balances
        if code == "BOOKED":
            fill = result["evidence"]["fill"]
            self.fills[fill["execution_id"]] = fill
        if code == "RELEASE":
            self.released[route] = result["released"]
        after = _balances(self.orders, self.fills, self.released)
        receipt = dict(result, n=n, route=route, before=before, after=after, frozen=self.frozen,
                       chain=_link(self.audit[n-1]["chain"] if n > 1 else digest(self.orders), row))
        db = self.db
        db.execute("INSERT INTO booking_audit VALUES (%s,%s)", (n, Jsonb(receipt)))
        if code in ("BOOKED", "RELEASE"):
            c = self.orders[route]["origin"]["approval"]["currency"]
            if code == "BOOKED":
                _count(db, "post")
                cost = fill["qty_delta"] * fill["price_minor"]
                db.execute("INSERT INTO booking_entry VALUES (%s,%s,%s,%s,%s,%s)",
                           (fill["execution_id"], n, Jsonb(fill), c, cost, cost))
                db.execute("UPDATE booking_position SET qty=qty+%s WHERE route=%s",
                           (fill["qty_delta"], route))
            else:
                _count(db, "release_call")
                db.execute("INSERT INTO booking_release VALUES (%s,%s,%s)",
                           (result["reservation_id"], n, result["released"]))
            db.execute("UPDATE booking_funds SET cash=%s, held=%s WHERE currency=%s",
                       (after["cash"][c], after["reserved"][c], c))
        db.execute("UPDATE booking_control SET applied=%s, seal=%s, frozen=%s",
                   (n, digest([self.seal, receipt]), self.frozen))
        # A silently skipped projection write must abort before the ACK.
        verified = _Ledger(db)
        require(verified.applied == n and verified.frozen == self.frozen, "WRITE_MISMATCH")
        return code


class Booking:
    """Trusted lab supplies Access, the original Account and a same-schema reconnect."""

    def __init__(self, access, lab, reconnect):
        self.access, self.lab, self.reconnect = access, lab, reconnect
        self._source, self._issuer = lab.source, lab.issuer

    @contextmanager
    def _transaction(self, db):
        store._idle(db)
        with ExitStack() as stack, db.transaction():
            _authorize(db, self.access)
            yield stack

    def initialize(self, db):
        with self._transaction(db):
            require(self.lab.source is self._source and self.lab.issuer is self._issuer, "SOURCE_CHANGED")
            orders = opening(store.committed(db), self.lab)
            db.execute(_DDL)
            db.execute("INSERT INTO booking_control VALUES (true,%s,0,0,%s,%s,NULL)",
                       (Jsonb(orders), digest(orders), digest(orders)))
            for route in (*STOCKS, *_OPTIONS):
                db.execute("INSERT INTO booking_position VALUES (%s,0)", (route,))
            b = _balances(orders, {}, {})
            for c, cash in b["cash"].items():
                db.execute("INSERT INTO booking_funds VALUES (%s,%s,%s)", (c, cash, b["reserved"][c]))
            for name in _COUNTERS:
                db.execute(f"CREATE SEQUENCE booking_{name}_count CACHE 1")
            for name in _TABLES:
                db.execute(f"""CREATE TRIGGER count_rows BEFORE INSERT OR UPDATE OR DELETE
                    ON booking_{name} FOR EACH ROW EXECUTE FUNCTION booking_count('booking_{name}_count')""")

    def _unknown(self):
        with self.reconnect() as reader:
            return dict(code="COMMIT_UNKNOWN", observed=self.observe(reader))

    def receive(self, db, *, route, event_id, report_id, raw, acceptance=None, source="LOCAL_SIM"):
        """Persist bytes before verification. Return a number only after successful commit."""
        try:
            with self._transaction(db):
                require(all(identifier(k) for k in (route, source, event_id, report_id))
                        and type(raw) is bytes and (acceptance is None or type(acceptance) is bytes),
                        "INVALID_DELIVERY")
                if source == "ACCOUNT":
                    require(self.access.verified_snapshot is True and acceptance is None, "FORBIDDEN")
                if (source == "OFFLINE_SAMPLE" and acceptance is None
                        and sha256(raw).hexdigest() in self.access.offline_digests):
                    db.execute("INSERT INTO booking_rejection(route,event_id,report_id,raw) "
                               "VALUES (%s,%s,%s,%s)", (route, event_id, report_id, raw))
                    return "OFFLINE_REJECTED"
                received, chain = db.execute("SELECT received,chain FROM booking_control FOR UPDATE").fetchone()
                row = (received+1, route, source, event_id, report_id, acceptance, raw)
                db.execute("INSERT INTO booking_inbox VALUES (%s,%s,%s,%s,%s,%s,%s)", row)
                db.execute("UPDATE booking_control SET received=%s, chain=%s", (row[0], _link(chain, row)))
                return row[0]
        except (OperationalError, InterfaceError):
            return self._unknown()

    def recover(self, db):
        try:
            with self._transaction(db) as stack:
                try:
                    book = _Ledger(db)
                except (KeyError, TypeError, ValueError, IndexError):
                    db.execute("UPDATE booking_control SET frozen='HISTORY_INVALID'")
                    return "HISTORY_INVALID"
                return book.settle(self.lab, self._source, self._issuer, stack)
        except (OperationalError, InterfaceError):
            return self._unknown()

    def observe(self, db):
        """No ACK or advancement. Read the persisted holdings and monotone DB counters."""
        with self._transaction(db):
            db.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            book = _Ledger(db, readonly=True)
            return dict(scope=SCOPE, orders=book.orders, balances=book.balances, positions=book.positions,
                        inbox=tuple(book.inbox),
                        audit=book.audit, fills=book.fills, released=book.released, frozen=book.frozen,
                        received=book.received, applied=book.applied, writes=_counts(db),
                        rejections=db.execute("SELECT * FROM booking_rejection ORDER BY n").fetchall())
