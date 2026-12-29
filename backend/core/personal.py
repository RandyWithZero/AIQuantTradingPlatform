"""Personal SIMULATOR/A long-only stocks. The local OMS owns the SQLite transaction."""

from dataclasses import dataclass
from datetime import datetime
from fractions import Fraction
from hashlib import sha256

from .markets.samples import decode, encode, positive


_OPENING = 1_000_000
_MARKETS = {"US-S": ("USD", 1, 1), "HK-S": ("HKD", 100, 5)}
_HEADER = encode(dict(version=1, environment="SIMULATOR", account_id="A", source="LOCAL_SIM",
                      live_enabled=False, allow_options=False, cash_minor={"USD": _OPENING, "HKD": _OPENING}))
_SEED = sha256(_HEADER).hexdigest()
_QUOTE = {"route", "at", "price_minor"}
_FILL = _QUOTE | {"strategy", "currency", "order_id", "execution_id", "qty", "fee_minor"}


def _require(ok, why):
    if not ok:
        raise ValueError(why)


def initialize(db):
    """Bootstrap once. If either table already exists require the complete history."""
    _require(db.in_transaction, "TRANSACTION_REQUIRED")
    if db.execute("SELECT 1 FROM sqlite_master WHERE name IN ('core_book','core_journal')").fetchone():
        _read(db)
        return
    db.execute("""CREATE TABLE core_book(
        id INTEGER PRIMARY KEY CHECK(id=1), opening BLOB NOT NULL,
        revision INTEGER NOT NULL, head TEXT NOT NULL)""")
    db.execute("""CREATE TABLE core_journal(
        seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, original BLOB NOT NULL,
        execution_id TEXT UNIQUE, order_id TEXT UNIQUE,
        securities_debit INTEGER NOT NULL, fee_debit INTEGER NOT NULL,
        cash_credit INTEGER NOT NULL CHECK(cash_credit=securities_debit+fee_debit),
        fingerprint TEXT NOT NULL)""")
    db.execute("INSERT INTO core_book VALUES(1,?,0,?)", (_HEADER, _SEED))


def _validate(kind, event):
    _require(type(event) is dict, "INVALID_EVENT")
    if kind == "MARK":
        _require(set(event) == _QUOTE, "INVALID_EVENT")
    elif kind == "BUY":
        # Existing BUY callbacks have no side. Keep their original bytes and chain.
        _require(set(event) == _FILL, "INVALID_EVENT")
    else:
        _require(kind == "SELL" and set(event) == (_FILL | {"side"}) and
                 event["side"] == "SELL", "INVALID_EVENT")
    route, at, price = event["route"], event["at"], event["price_minor"]
    _require(type(route) is str and route in _MARKETS, "INVALID_STOCK_ROUTE")
    currency, lot, tick = _MARKETS[route]
    _require(type(at) is str and len(at) == 24 and at.endswith("Z") and
             datetime.fromisoformat(at[:-1]).isoformat(timespec="milliseconds") == at[:-1],
             "INVALID_TIMESTAMP")
    if kind != "MARK" or price is not None:
        _require(positive(price) and price % tick == 0, "INVALID_PRICE")
    if kind != "MARK":
        for key in ("strategy", "order_id", "execution_id"):
            value = event[key]
            _require(type(value) is str and 0 < len(value) <= 128 and value.isprintable()
                     and value == value.strip(), "INVALID_ID")
        _require(event["currency"] == currency, "CURRENCY_MISMATCH")
        _require(positive(event["qty"]) and event["qty"] % lot == 0, "INVALID_QUANTITY")
        _require(type(event["fee_minor"]) is int and 0 <= event["fee_minor"] <= _OPENING, "INVALID_FEE")
    return currency


def _bps(rate):
    return None if rate is None else round(rate * 10_000)


@dataclass
class _Performance:
    # The denominator is the one account's opening cash in this currency.
    shares: int = 0
    cash_flow: int = 0
    open_cost: Fraction = Fraction(0)
    fees: int = 0
    closed_net: int = 0
    closed_trades: int = 0
    wins: int = 0
    peak: int = _OPENING
    net: int | None = None
    drawdown: Fraction | None = Fraction(0)

    def fill(self, shares_delta, cash_credit, fee):
        if shares_delta > 0:
            self.open_cost += cash_credit
        else:
            # Carry the exact unallocated entry fees until the final share exits.
            self.open_cost *= Fraction(self.shares + shares_delta, self.shares)
        self.shares += shares_delta
        self.cash_flow -= cash_credit
        self.fees += fee
        if not self.shares:
            self.closed_trades += 1
            self.wins += int(self.cash_flow > self.closed_net)
            self.closed_net = self.cash_flow

    def mark(self, price):
        if self.shares and price is None:
            self.net = self.drawdown = None
            return
        self.net = self.cash_flow + (self.shares * price if self.shares else 0)
        equity = _OPENING + self.net
        self.peak = max(self.peak, equity)
        if self.drawdown is not None:
            self.drawdown = max(self.drawdown, Fraction(self.peak - equity, self.peak))

    def metrics(self):
        return dict(net_minor=self.net, fees_minor=self.fees,
                    realized_minor=round(self.cash_flow + self.open_cost),
                    closed_trades=self.closed_trades,
                    return_bps=None if self.net is None else _bps(Fraction(self.net, _OPENING)),
                    win_rate_bps=_bps(Fraction(self.wins, self.closed_trades)) if self.closed_trades else None,
                    max_drawdown_bps=_bps(self.drawdown))


class _Book:
    """Transient projection. Only the original journal and its head are durable."""

    def __init__(self):
        self.seq, self.head = 0, _SEED
        self.fills, self.marks, self.last, self.performance = {}, {}, {}, {}
        self.orders = set()
        self.accounts = {code: dict(currency=code, cash_minor=_OPENING, shares=0)
                         for code, _, _ in _MARKETS.values()}

    def apply(self, kind, event):
        currency = _validate(kind, event)
        at, price = event["at"], event["price_minor"]
        execution, order = event.get("execution_id"), event.get("order_id")
        cost = fee = 0
        if kind != "MARK":
            if execution in self.fills:
                _require(self.fills[execution] == event, "EXECUTION_CONFLICT")
                return None
            _require(order not in self.orders, "ORDER_ALREADY_FILLED")
            qty, fee = event["qty"], event["fee_minor"]
            account = self.accounts[currency]
            group = self.performance.setdefault((event["strategy"], currency), _Performance())
            if kind == "SELL":
                _require(group.shares > 0, "NO_POSITION")
                _require(qty <= group.shares, "INSUFFICIENT_SHARES")
                qty = -qty
            cost = qty * price
            _require(cost + fee <= account["cash_minor"], "INSUFFICIENT_CASH")
            account["cash_minor"] -= cost + fee
            account["shares"] += qty
            self.orders.add(order)
            self.fills[execution] = event
            group.fill(qty, cost + fee, fee)
        else:
            key = (currency, at)
            if key in self.marks:
                _require(self.marks[key] == price, "MARK_CONFLICT")
                return None
            self.marks[key] = price
        _require(at >= self.last.get(currency, ""), "TIME_REGRESSION")
        self.last[currency] = at
        # A same-time explicit quote (including None) outranks the fill price.
        valuation = self.marks.get((currency, at), price)
        for (_, code), metrics in self.performance.items():
            if code == currency:
                metrics.mark(valuation)
        self.seq += 1
        self.head = sha256(encode([self.head, self.seq, kind, event, cost, fee])).hexdigest()
        return self.seq, kind, encode(event), execution, order, cost, fee, cost + fee, self.head


def _read(db):
    # One SQLite statement also gives autocommit readers a consistent snapshot.
    rows = db.execute("""SELECT b.opening,b.revision,b.head,j.*
                         FROM core_book b LEFT JOIN core_journal j ON 1=1
                         ORDER BY j.seq""")
    book = _Book()
    revision = head = None
    for opening, revision, head, *row in rows:
        _require(opening == _HEADER, "INVALID_OPENING")
        if row[0] is not None:
            expected = book.apply(row[1], decode(row[2]))
            _require(expected is not None and tuple(row) == expected, "INVALID_POSTING")
    _require((revision, head) == (book.seq, book.head), "INCOMPLETE_HISTORY")
    return book


def _append(db, kind, event):
    _require(db.in_transaction, "TRANSACTION_REQUIRED")
    book = _read(db)
    previous = book.head
    row = book.apply(kind, event)
    if row is None:
        return "DUPLICATE"
    inserted = db.execute("INSERT INTO core_journal VALUES(?,?,?,?,?,?,?,?,?)", row)
    _require(inserted.rowcount == 1, "POSTING_MISSING")
    updated = db.execute("""UPDATE core_book SET revision=?, head=?
                            WHERE id=1 AND revision=? AND head=?""",
                         (book.seq, book.head, book.seq - 1, previous))
    _require(updated.rowcount == 1, "BOOK_CHANGED")
    return "MARKED" if kind == "MARK" else "BOOKED"


def post(db, fill):
    """Internal, only after OMS has verified the original full fill and source."""
    _require(type(fill) is dict, "INVALID_EVENT")
    kind = "SELL" if fill.get("side") == "SELL" else "BUY"
    return _append(db, kind, fill)


def mark(db, quote):
    """Record one valuation point, including explicit missing quotes."""
    return _append(db, "MARK", quote)


def snapshot(db):
    """Read in the caller's snapshot. Never repair missing history or convert FX."""
    book = _read(db)
    return dict(accounts=list(book.accounts.values()), fills=list(book.fills.values()),
                metrics=[dict(strategy=name, currency=ccy, **group.metrics())
                         for (name, ccy), group in sorted(book.performance.items())])
