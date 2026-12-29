export const isDelisting = scenario => scenario === 'settled' || scenario === 'unknown'

const money = value => typeof value === 'string' && /^-?(?:0|[1-9]\d*)\.\d\d$/.test(value) && value !== '-0.00'
// Only compare validated decimal strings. Never use the checks to populate the UI.
const cents = value => BigInt(value.replace('.', ''))
const utc = value => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)
const pointFields = ['id','at','cash','shares','fees','equity']

function matchesOriginal(leg, original, key) {
  const prefix = original?.prefix?.[key]
  const buy = original?.[key]?.fills?.[0]
  return Array.isArray(prefix) && prefix.length === 3 &&
    leg.initial === original[key]?.marks?.[0] && leg.initial === prefix[0]?.equity &&
    buy?.side === 'buy' && leg.quantity === buy.quantity && leg.buyPrice === buy.price &&
    prefix.every((p,i) => pointFields.every(field => p?.[field] === leg.points[i][field]))
}

// Both paths have already been compared by the generator. Validate the
// selected pair before showing either column, without pricing in the browser.
export function validSettlement(data,route,scenario,original) {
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
        !Number.isSafeInteger(leg.quantity) || leg.quantity <= 0 ||
        leg.shares !== (pending ? leg.quantity : 0) || leg.pending !== leg.shares ||
        !Array.isArray(leg.points) || leg.points.length !== 4) return false
    for (const [i,p] of leg.points.entries()) {
      if (p?.id !== route[0]+(i+1) || !utc(p.at) || p.at !== data.strategy.points[i].at ||
          (i > 0 && p.at <= leg.points[i-1].at) ||
          !money(p.cash) || !money(p.fees) || !Number.isInteger(p.shares) ||
          (i < 3 ? !money(p.equity) : !outcome(p.equity))) return false
    }
    if (!matchesOriginal(leg, original, key)) return false
    const [, ,buy,end] = leg.points
    if (buy.shares !== leg.quantity || buy.fees !== leg.fees || end.shares !== leg.shares ||
        end.cash !== leg.cash || end.equity !== leg.equity || end.fees !== leg.fees ||
        (pending ? end.cash !== buy.cash : end.cash !== end.equity)) return false
    if (!pending && (cents(leg.equity) - cents(leg.initial) !== cents(leg.net) ||
        cents(end.cash) - cents(buy.cash) !== cents(leg.credit) ||
        cents(leg.credit) !== cents(data.price) * BigInt(leg.quantity))) return false
  }
  return pending || cents(data.strategy.net) - cents(data.hold.net) === cents(data.comparison)
}
