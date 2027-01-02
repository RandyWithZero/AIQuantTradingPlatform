"""One synthetic 2-for-1 per equity. Prices and balances are in local cents."""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from hashlib import sha256

from .micro import INITIAL, MARKETS, SEED, STRATEGY, Point, _encode, _index, estimate, invalid
from .overnight import MS, Overnight, money, schedule, stamp


@dataclass(frozen=True)
class Notice:
    route: str
    event_id: str
    announced: datetime
    received: datetime
    available: datetime
    effective: datetime
    factor: int = 2


@dataclass(frozen=True)
class SplitPoint(Point):
    raw: int | None
    research: tuple[Decimal, ...]
    notice: Notice | None
    adjusted_now: bool
    carrying_cost: int  # total execution value of open shares, fees separate

    @property
    def unit_cost(self):
        return Decimal(self.carrying_cost) / self.shares if self.shares else None


def tape(route):
    first, second, buy, last, opening, bar, _, sell, mark = schedule(route)
    old = second.price
    new = old // 2
    # Replace Friday's last quote with the last completed minute. Use a
    # simultaneous opening print to probe the exact first instant ex-split.
    close = last.source + timedelta(seconds=1)
    final_bar = replace(last, kind="B", source=close, received=close + MS,
                        available=close + 2 * MS, price=old)
    exit_at = bar.source + timedelta(seconds=1)
    return (first, second, replace(buy, price=old), final_bar,
            replace(opening, received=opening.source, available=opening.source, price=new),
            replace(bar, price=new),
            replace(sell, source=exit_at, received=exit_at + MS, available=exit_at + 2 * MS, price=new),
            replace(mark, price=new))


def announcement(route):
    close, opening = tape(route)[3:5]
    return Notice(route, route + "-split-1", close.source, close.received,
                  close.available, opening.source)


def visible(route, notices, at):
    """Only one immutable notice is supported. Future deliveries cannot conflict yet."""
    known = None
    for n in notices:
        if n.route != route or max(n.announced, n.received, n.available) > at:
            continue
        if not n.announced <= n.received <= n.available:
            raise ValueError("invalid announcement clock")
        if not n.event_id or type(n.factor) is not int or n.factor != 2:
            raise ValueError("invalid split terms")
        if known is not None and n != known:
            raise ValueError("conflicting split notices")
        known = n
    return known


def replay(route, events, notices, *, benchmark=False, cost=1):
    """Fixed raw tape, two decision windows, no settlement or trading interfaces."""
    if type(cost) is not int or cost not in (0, 1, 2):
        raise ValueError("invalid cost")
    market = MARKETS[route]
    slots = tape(route)
    opening = slots[4].source
    by_id = _index(slots, events)
    if any(e.revises is not None or e.kind not in ("B", "Q") for e in by_id.values()):
        raise ValueError("unsupported split input")
    notices = tuple(notices)
    cash, shares, fees, carrying = INITIAL, 0, 0, 0
    factor = 1
    target = pending = None
    bars = ()
    points = []
    for i, slot in enumerate(slots):
        at = slot.available
        event = by_id.get(slot.id)
        error = invalid(event, slot, market.tick)
        raw = None if error else event.price
        notice = visible(route, notices, at)
        # The supplied Monday tape starts in new units. Never infer a ratio
        # from a price drop, or value old shares against an ex-split quote.
        if notice and notice.effective != opening:
            raise ValueError("split does not match raw tape")
        adjusted = notice is not None and at >= notice.effective and factor == 1
        if adjusted:
            factor = notice.factor
            shares *= factor
            if target is not None:
                target *= factor
        if at >= opening and factor == 1:
            error = "SPLIT_UNCONFIRMED"

        # Friday has an unsampled gap before the final minute. Only the
        # last Friday bar and first Monday bar straddle the split.
        if i == 3:
            bars = ()
        if slot.kind == "B":
            bars = () if error else (*bars[-1:], event)
        research = tuple(Decimal(b.price) / (factor if b.source < opening else 1)
                         for b in bars) if not error else ()
        reason = error
        signal = trade = None
        if slot.kind == "B" and len(research) == 2:
            size = market.size * factor
            desired = size if benchmark or research[1] > research[0] else 0
            if desired != target:
                signal = target = desired
                pending = slot if target != shares else None
        elif slot.kind == "Q" and pending is not None:
            if not error:
                trade, reason = estimate(pending, event, at, target - shares, cash, market.tick, cost)
                if trade:
                    cash, shares = trade.cash, target
                    fees += trade.fee
                    carrying = shares * trade.price  # only full entry or full exit
            pending = None

        equity = None if error else cash + shares * raw
        digest = None
        if not error:
            evidence = [STRATEGY, "split-v1", route, slot.id, at, asdict(event),
                        [asdict(b) for b in bars], list(map(str, research)),
                        asdict(notice) if notice else None]
            digest = sha256(_encode(evidence)).hexdigest()
        points.append(SplitPoint(slot.id, at, signal, bars, trade, reason, cash, shares,
                                 equity, fees, digest, raw, research, notice, adjusted, carrying))
    return Overnight(INITIAL, tuple(points))


def main():
    print(f"SYNTHETIC ONLY | split-v1 | {STRATEGY} | seed={SEED}")
    for route, market in MARKETS.items():
        notice = announcement(route)
        print(route, market.currency, "announced", stamp(notice.announced),
              "received", stamp(notice.received), "available", stamp(notice.available),
              "effective", stamp(notice.effective))
        for name, hold in (("strategy", False), ("buy & hold", True)):
            result = replay(route, tape(route), [notice], benchmark=hold)
            print(name, "id | UTC | notice | adjusted now | raw | research | signal | fill | "
                        "cash | shares | unit cost | fees | equity | status")
            for p in result.points:
                fill = "-" if not p.trade else f"{p.trade.shares:+d}@{money(p.trade.price)}"
                print(p.event, stamp(p.at), p.notice.event_id if p.notice else "-", p.adjusted_now,
                      money(p.raw), ",".join(map(money, p.research)) or "-",
                      "-" if p.signal is None else p.signal, fill, money(p.cash), p.shares,
                      money(p.unit_cost), money(p.fees), money(p.equity), p.reason or "OK", sep=" | ")
            loss = "NA" if result.drawdown is None else f"{result.drawdown:.3%}"
            print(f"fills={len(result.trades)} net={money(result.profit)} "
                  f"turnover={result.turnover:.3%} max_drawdown={loss}")


if __name__ == "__main__":
    main()
