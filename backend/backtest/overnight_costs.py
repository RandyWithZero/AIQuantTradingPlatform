"""Compare overnight-v1 fills at 0x, 1x and 2x costs in each book's currency."""

from .micro import INITIAL, MARKETS, SEED, STRATEGY
from .overnight import money, replay, schedule


def summary(result):
    """Gross traded amounts exclude fees. Spread and slippage are already in fill prices."""
    fills = result.trades
    bought = sum(t.shares * t.price for t in fills if t.shares > 0)
    sold = sum(-t.shares * t.price for t in fills if t.shares < 0)
    return (
        len(fills), money(bought), money(sold), money(bought + sold),
        f"{result.turnover:.3%}", money(sum(t.spread for t in fills)),
        money(sum(t.slippage for t in fills)), money(sum(t.fee for t in fills)),
        money(result.profit),
    )


def main():
    print(f"SYNTHETIC ONLY | overnight-v1 | {STRATEGY} | seed={SEED} | initial={money(INITIAL)}")
    print("currency | book | cost | fills | buy | sell | total | turnover | half-spread | slippage | fees | net")
    for route, market in MARKETS.items():
        events = schedule(route)
        for book, hold in (("strategy", False), ("hold", True)):
            for cost in (0, 1, 2):
                result = replay(route, events, benchmark=hold, cost=cost)
                print(market.currency, book, f"{cost}x", *summary(result), sep=" | ")


if __name__ == "__main__":
    main()
