"""Ordinary stock backtest on bt. One independent strategy and cash book per currency."""

from dataclasses import replace
from importlib.metadata import version

from .micro import INITIAL, MARKETS, STRATEGY, Point, Replay, Trade, invalid, sample, validate_strategy

BT_VERSION = "1.4.1"


class BacktestUnavailable(RuntimeError):
    """The locked engine cannot supply a complete, reconciled replay."""


class DependencyUnavailable(BacktestUnavailable):
    """The locked dependencies could not be loaded."""


class ReconciliationFailed(BacktestUnavailable):
    """A book or replay completeness check failed."""


def _dependencies():
    # Keep startup, control, and the saved-strategy replay independent of bt.
    try:
        bt_version = version("bt")
        if bt_version != BT_VERSION or version("ffn") != "1.4.1":
            raise ImportError("unexpected engine version")
        import bt
        import pandas as pd
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        raise DependencyUnavailable("BACKTEST_ENGINE_UNAVAILABLE") from exc
    return bt, pd, bt_version


def _integer(value):
    # bt uses doubles. Reject fractional or unsafe minor units instead of rounding.
    if not abs(value) < 2**53 or value != int(value):
        raise ReconciliationFailed("BACKTEST_RECONCILIATION_FAILED")
    return int(value)


def _calendar(route, events):
    tape = {e.id: e for e in events}
    slots = sample(route)
    if len(tape) != len(events) or tape.keys() - {s.id for s in slots}:
        raise ValueError("duplicate or unknown event")
    rows, marks = {}, []
    for slot in slots:
        event = tape.get(slot.id)
        error = invalid(event, slot, MARKETS[route].tick)
        # Missing prices cannot mark an open bt position. Keep only a prior
        # accounting mark internally. No signal, trade or reported equity uses it.
        visible = None if error else event
        rows[slot.available] = (replace(slot, price=None), visible, error)
        marks.append(visible.price if visible else (marks[-1] if marks else 0))
        if error == "SETTLEMENT_UNKNOWN" or (visible and visible.kind == "D"):
            break
    return rows, marks


def _execute(book, stock, decision, quote, delta, tick, cost):
    if quote.source <= decision.available:
        return None, "NOT_AFTER_DECISION"
    if quote.depth < abs(delta):
        return None, "DEPTH"
    # Accessing price refreshes an idle security at the current bt timestamp.
    if _integer(stock.price) != quote.price:
        raise ReconciliationFailed("BACKTEST_RECONCILIATION_FAILED")
    total, principal, fee, impact = map(_integer, stock.outlay(delta))
    price, remainder = divmod(principal, delta)
    component = abs(delta) * tick * cost
    if remainder or impact != 2 * component or fee != 100 * cost or total != principal + fee:
        raise ReconciliationFailed("BACKTEST_RECONCILIATION_FAILED")
    if price <= 0:
        return None, "INVALID_FILL"
    cash = _integer(book.capital)
    if total > cash:
        return None, "CASH"
    before = _integer(stock.position)
    stock.transact(delta)
    book.update(book.now)
    balance = _integer(book.capital)
    if (balance != cash - total or _integer(stock.position) != before + delta
            or _integer(book.fees.loc[book.now]) != fee or _integer(stock.bidoffer_paid) != impact):
        raise ReconciliationFailed("BACKTEST_RECONCILIATION_FAILED")
    return Trade(decision.id, quote.id, book.now.to_pydatetime(), delta, price,
                 component, component, fee, balance), None


def _algo(route, rows, qty, min_move_bps, cost, benchmark):
    """bt invokes this AlgoStack callback once per dated observation."""
    def on_event(book):
        slot, event, error = rows[book.now.to_pydatetime()]
        state = book.perm
        stock = book.children[route]
        reason = error
        signal = trade = None
        basis = ()
        if slot.kind == "B":
            previous = state.get("previous")
            if previous and event and event.kind == "B":
                rising = (event.price - previous.price) * 10_000 > previous.price * min_move_bps
                target = qty if benchmark or rising else 0
                if target != state.get("target"):
                    signal = state["target"] = target
                    basis = (previous, event)
                    delta = target - _integer(stock.position)
                    if delta:
                        state["pending"] = (slot, delta)
            state["previous"] = event
        else:
            pending = state.pop("pending", None)  # expires even on a missing or late quote
            if pending and event:
                decision, delta = pending
                trade, reason = _execute(book, stock, decision, event, delta, MARKETS[route].tick, cost)

        cash, shares = _integer(book.capital), _integer(stock.position)
        equity = None if error else _integer(book.value)
        if event and event.kind == "D":
            # Terminal distribution of the marked value, not a commissioned sale.
            cash, shares = equity, 0
        state.setdefault("points", []).append(Point(slot.id, slot.available, signal, basis, trade,
                                                     reason, cash, shares, equity))
        return True

    return on_event


def simulate(route, events, *, qty, min_move_bps, cost=1, benchmark=False):
    """Only differential tests vary cost or use the buy-and-hold control."""
    validate_strategy(route, qty, min_move_bps)
    if type(cost) is not int or cost not in (0, 1, 2):
        raise ValueError("invalid experiment")
    rows, marks = _calendar(route, events)
    bt, pd, bt_version = _dependencies()
    try:
        data = pd.DataFrame({route: marks}, index=pd.DatetimeIndex(list(rows)), dtype=float)
        # bt charges half the full width per side: one tick spread + one tick slip.
        width = pd.DataFrame(4 * MARKETS[route].tick * cost, index=data.index, columns=data.columns)
        algo = _algo(route, rows, qty, min_move_bps, cost, benchmark)
        strategy = bt.Strategy(STRATEGY, [algo], children=[bt.Security(route)])
        trial = bt.Backtest(strategy, data, initial_capital=INITIAL, integer_positions=True,
                            commissions=lambda shares, price: 100 * cost,
                            additional_data={"bidoffer": width}, progress_bar=False)
        trial.run()
    except BacktestUnavailable:
        raise
    except ImportError as exc:
        # A dependency can also be imported lazily during construction or replay.
        raise DependencyUnavailable("BACKTEST_ENGINE_UNAVAILABLE") from exc
    except (OSError, ArithmeticError, TypeError, ValueError, RuntimeError) as exc:
        # Config was validated before construction. Fail the whole report.
        raise BacktestUnavailable("BACKTEST_ENGINE_UNAVAILABLE") from exc
    points = tuple(trial.strategy.perm.get("points", ()))
    if tuple(p.at for p in points) != tuple(rows):
        raise ReconciliationFailed("BACKTEST_INCOMPLETE")
    # Reuse the checked distribution version. Read only the already loaded module.
    module = vars(bt)
    name = module.get("__name__")
    declared = module.get("__version__", bt_version)
    engine = None
    if type(name) is str and name == "bt" and type(declared) is str and declared == bt_version:
        engine = (name, bt_version)
    return Replay(INITIAL, points, engine=engine)
