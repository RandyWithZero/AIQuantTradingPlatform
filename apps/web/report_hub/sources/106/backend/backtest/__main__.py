"""Print a self-contained report for both synthetic tapes."""

from decimal import Decimal

from .micro import MARKETS, SAMPLE_SHA256, SEED, STRATEGY, replay, sample, verify_prefixes


def money(cents):
    return "NA" if cents is None else f"{Decimal(cents) / 100:.2f}"


def report(route):
    events = sample(route)
    baseline = replay(route, events)
    verify_prefixes(route, events, baseline)
    print(f"\n{route} | {MARKETS[route].currency} | bars=3 | prefix checks OK")
    for label, result in (("strategy", baseline), ("buy & hold", replay(route, events, benchmark=True))):
        print(f"{label} | initial={money(result.initial)}")
        for p in result.points:
            at = p.at.isoformat(timespec="milliseconds").replace("+00:00", "Z")
            if p.signal is not None:
                sources = ", ".join(f"{e.id}={money(e.price)}" for e in p.basis)
                print(f"  {at} {p.event} target={p.signal} [{sources}]")
            if p.reason:
                print(f"  {at} {p.event} {p.reason}")
            if p.trade:
                t = p.trade
                print(f"  {at} {t.signal}->{t.quote} {t.shares:+d} @ {money(t.price)} "
                      f"spread={money(t.spread)} slip={money(t.slippage)} fee={money(t.fee)} "
                      f"cash={money(t.cash)} shares={p.shares}")
        net = result.profit
        rate = "NA" if net is None else f"{Decimal(net) / result.initial:.3%}"
        drawdown = result.drawdown
        loss = "NA" if drawdown is None else f"{drawdown:.3%}"
        print(f"  equity={money(result.points[-1].equity)} net={money(net)} ({rate}) "
              f"max_drawdown={loss} turnover={result.turnover:.3%} fills={len(result.trades)}")
    profits = [money(replay(route, events, cost=x).profit) for x in (0, 1, 2)]
    print("strategy net at 0x/1x/2x costs:", " / ".join(profits))


def main():
    print(f"SYNTHETIC ONLY | {STRATEGY} | seed={SEED} | micro-129-v1 sha256={SAMPLE_SHA256}")
    for route in MARKETS:
        report(route)


if __name__ == "__main__":
    main()
