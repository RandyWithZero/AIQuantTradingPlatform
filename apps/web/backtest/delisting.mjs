export const isDelisting = scenario => scenario === 'settled' || scenario === 'unknown'

const money = value => typeof value === 'string' && /^-?\d+\.\d\d$/.test(value)
const utc = value => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)

// Both paths have already been compared by the generator. Validate the
// selected pair before showing either column, without pricing in the browser.
export function validSettlement(data,route,scenario) {
  const pending = scenario === 'unknown'
  const outcome = value => pending ? value === 'NA' : money(value)
  if (!isDelisting(scenario) || data?.route !== route || data.scenario !== scenario ||
      !outcome(data.price) || !outcome(data.comparison)) return false
  for (const key of ['strategy','hold']) {
    const leg = data[key]
    if (leg?.book !== key || leg.reason !== (pending ? 'SETTLEMENT_UNKNOWN' : null) ||
        ![leg.initial,leg.cash,leg.fees,leg.buyPrice].every(money) ||
        ![leg.credit,leg.equity,leg.net].every(outcome) ||
        (pending ? leg.drawdown !== 'NA' : typeof leg.drawdown !== 'string' || !/^\d+\.\d{3}%$/.test(leg.drawdown)) ||
        !Number.isInteger(leg.quantity) || leg.quantity <= 0 ||
        leg.shares !== (pending ? leg.quantity : 0) || leg.pending !== leg.shares ||
        !Array.isArray(leg.points) || leg.points.length !== 4) return false
    for (const [i,p] of leg.points.entries()) {
      if (p?.id !== route[0]+(i+1) || !utc(p.at) || p.at !== data.strategy.points[i].at ||
          (i > 0 && p.at <= leg.points[i-1].at) ||
          !money(p.cash) || !money(p.fees) || !Number.isInteger(p.shares) ||
          (i < 3 ? !money(p.equity) : !outcome(p.equity))) return false
    }
    const [, ,buy,end] = leg.points
    if (buy.shares !== leg.quantity || buy.fees !== leg.fees || end.shares !== leg.shares ||
        end.cash !== leg.cash || end.equity !== leg.equity || end.fees !== leg.fees ||
        (pending ? end.cash !== buy.cash : end.cash !== end.equity)) return false
  }
  return true
}
