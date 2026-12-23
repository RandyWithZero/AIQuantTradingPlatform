"""Independent simulator observations. All worker processes use the same append-only trace."""
import json
import os
import sys
import threading
from contextlib import contextmanager
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

from backend.oms.handoff import evidence

from .plan import OPTIONS, STOCKS, wire

COVERAGE = json.loads(Path("contracts/simulator-handoff/coverage.json").read_bytes())
PROTECTED = {
    "backend.risk.markets.gate": {"_stock"},
    "backend.risk.markets.issuer": {"check", "_stock"},
    "backend.risk.markets.issuance": {"_sign"},
    "backend.oms.stock": {"intake", "receive", "dispatch", "_submit", "_release"},
    "backend.oms.handoff": {"_submit", "release"},
    "backend.simulator.markets.gateway": {"submit", "match"},
    "backend.simulator.markets.journal": {"submit", "match"},
    "backend.core.markets.stocks": {"apply", "_fill"},
    "backend.core.markets.booking": {"_count"},
}
LEGACY_REVIEW = "backend.core.markets.stocks.apply"


def marker():
    """Every monitored thread/process must demonstrate a working call hook."""


@contextmanager
def profile(path):
    def trace(frame, event, arg):
        if event != "call":
            return
        module, name = frame.f_globals.get("__name__"), frame.f_code.co_name
        if frame.f_code is marker.__code__ or name in PROTECTED.get(module, ()):
            label = module + "." + name
            # A frozen read revalidates the sole rejection from the stored receipt.
            if label == LEGACY_REVIEW and frame.f_back.f_back.f_code.co_name == "_restore":
                label += ".restore"
            with path.open("a", encoding="utf8") as f:
                f.write(json.dumps([os.getpid(), threading.get_ident(), label]) + "\n")

    previous, workers = sys.getprofile(), threading.getprofile()
    threading.setprofile(trace)
    sys.setprofile(trace)
    try:
        marker()
        yield
        marker()
        assert sys.getprofile() is trace and threading.getprofile() is trace
    finally:
        sys.setprofile(previous)
        threading.setprofile(workers)


def install(db):
    # Transaction rollback cannot undo a sequence advance. Only the disposable QA schema is instrumented.
    db.execute("""
        CREATE SEQUENCE qa_seen;
        CREATE FUNCTION qa_count() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM nextval('qa_seen');
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END $$;
    """)
    for table in ("oms_fact", "oms_audit", "oms_control", "booking_entry", "booking_release",
                  "booking_position", "booking_funds"):
        db.execute(f"CREATE TRIGGER qa_write BEFORE INSERT OR UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION qa_count()")


class LegacyWrites:
    """Observe the two actual legacy schemas, independently of the funded account."""

    OMS = ("oms_fact", "oms_audit", "oms_control")
    CORE = ("core_account", "core_delivery", "core_receipt", "offline_rejection")

    def __init__(self, oms, core):
        self.sources = ((oms, self.OMS), (core, self.CORE))
        for conn, tables in self.sources:
            conn.execute("""
                CREATE FUNCTION qa_legacy_count() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    PERFORM nextval(format('%I.%I', TG_TABLE_SCHEMA, 'qa_' || TG_TABLE_NAME)::regclass);
                    IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
                    RETURN NEW;
                END $$;
            """)
            for table in tables:
                # Table names come exclusively from the fixed lists above.
                conn.execute(f"CREATE SEQUENCE qa_{table}")
                conn.execute(f"CREATE TRIGGER qa_write BEFORE INSERT OR UPDATE OR DELETE ON {table} "
                             "FOR EACH ROW EXECUTE FUNCTION qa_legacy_count()")
                conn.execute(f"CREATE TRIGGER qa_clear BEFORE TRUNCATE ON {table} "
                             "FOR EACH STATEMENT EXECUTE FUNCTION qa_legacy_count()")

    def read(self):
        return {
            table: conn.execute(f"SELECT CASE WHEN is_called THEN last_value ELSE 0 END "
                                f"FROM qa_{table}").fetchone()[0]
            for conn, tables in self.sources for table in tables
        }

    @staticmethod
    def allowance(target):
        if target == "MIMIC":
            # Enqueue and advance once. The frozen read must only reconstruct the receipt.
            return dict(core_account=2, core_delivery=1, core_receipt=1)
        if target in STOCKS:
            return dict(offline_rejection=1)
        assert target is None
        return {}

    @classmethod
    def verify(cls, before, after, allowed):
        expected = dict.fromkeys(cls.OMS + cls.CORE, 0)
        assert before == expected
        assert after == (expected | allowed), f"unexpected legacy writes: {after}, allowed: {allowed}"


def sample(t, book):
    with t.connect() as db:
        ledger = book.observe(db)
        oms = evidence(db)
        writes, = db.execute("SELECT CASE WHEN is_called THEN last_value ELSE 0 END FROM qa_seen").fetchone()
    issuer = asdict(t.account.issuer.counts)
    counts = t.source.counts()
    orders = list(oms["orders"].values())
    funds, positions = ledger["balances"], ledger["positions"]

    def facts(kind):
        return sum(len(o["facts"][kind]) for o in orders)

    def total(kind):
        return sum(c[kind] for c in counts.values())

    values = dict(authorization=issuer["authorizations"], hold_count=issuer["reservations"],
                  hold_USD=funds["reserved"]["USD"], hold_HKD=funds["reserved"]["HKD"],
                  claimable_work=sum(o["state"]["status"] == "READY" for o in orders),
                  attempt=facts("attempt"), consumption=facts("consumption"), call_mark=facts("call"),
                  gateway_call=total("calls"), accepted=total("acceptances"), execution=total("fills"),
                  booking=len(ledger["fills"]), cash_USD=funds["cash"]["USD"], cash_HKD=funds["cash"]["HKD"],
                  US_S_shares=positions["US-S"], HK_S_shares=positions["HK-S"],
                  option_position=sum(positions[r] for r in OPTIONS))
    assert list(values) == COVERAGE["metrics"] and all(type(v) is int for v in values.values())
    assert len(ledger["writes"]) == 18 and len(counts) == len(orders) == 2
    return dict(values=values, writes=writes, core=ledger["writes"], gateway=counts,
                issuer=issuer, positions=positions, oms=sha256(wire(oms)).hexdigest(),
                issuer_audit=sha256(wire(list(map(asdict, t.account.issuer.audit)))).hexdigest())


@contextmanager
def observe(pair, trace, route, step, case, originals, *, allowed=None, legacy=None, target=None):
    assert route in OPTIONS and step in COVERAGE["checkpoints"] and originals
    start = trace.stat().st_size if trace.exists() else 0
    before = sample(*pair)
    assert target is None or legacy is not None
    permitted = LegacyWrites.allowance(target)
    if legacy is not None:
        before["legacy"] = legacy.read()
    with profile(trace):
        yield
    after = sample(*pair)
    if legacy is not None:
        after["legacy"] = legacy.read()
    events = [json.loads(line) for line in trace.read_bytes()[start:].splitlines()]
    calls = [name for _, _, name in events if not name.endswith(".marker")]
    expected = dict(before, core=before["core"].copy())
    for k, delta in (allowed or {}).items():
        assert k in {"control", "inbox", "audit", "rejection"}
        expected["core"][k] += delta
    print("Z0", case, json.dumps(dict(ref=f"audit/{route}/{step}", before=before, after=after,
                                     events=events, offset=start, allowed=allowed, legacy_allowed=permitted,
                                     hashes=[sha256(raw).hexdigest() for raw in originals]), sort_keys=True))
    assert len(events) >= 2 and events[0][-1].endswith(".marker") and events[-1][-1].endswith(".marker")
    assert calls == ([LEGACY_REVIEW, LEGACY_REVIEW + ".restore"] if target == "MIMIC" else [])
    if legacy is not None:
        legacy.verify(before["legacy"], after["legacy"], permitted)
        expected["legacy"] = before["legacy"] | permitted
    assert after == expected
