// Only the fixed two-session experiment is supported. Never substitute a
// different market, book or cost tier when a selected result is missing.
const money = value => typeof value === 'string' && /^-?\d+\.\d{2}$/.test(value)
const utc = value => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)
const count = value => Number.isSafeInteger(value) && value >= 0

function complete(row,route,scenario,cost,book) {
  if (row?.route !== route || row.scenario !== scenario || row.cost !== cost || row.book !== book ||
      !count(row.fills) || !count(row.shares) ||
      !['buy','sell','total','spread','slippage','fees'].every(key => money(row[key])) ||
      !(money(row.net) || row.net === 'NA') ||
      typeof row.turnover !== 'string' || !/^\d+\.\d{3}%$/.test(row.turnover)) return false

  const gap = scenario === 'gap'
  if (gap) {
    if (![row.drawdown,row.peak,row.trough].every(v => v === 'NA')) return false
  } else if (typeof row.drawdown !== 'string' || !/^\d+\.\d{6}%$/.test(row.drawdown) ||
             !utc(row.peak) || !utc(row.trough)) return false

  return Array.isArray(row.points) && row.points.length === 9 && row.points.every((p,i) =>
    p?.id === route[0]+(i+1) && utc(p.at) && money(p.fees) &&
    (gap && i === 4 ? p.equity === 'NA' : money(p.equity)))
}

export function selectedPair(report,route,currency,scenario,cost) {
  const market = report?.markets?.[route]
  if (market?.currency !== currency) return null
  const pair = market.scenarios?.[scenario]?.[cost]
  if (!['strategy','hold'].every(book => complete(pair?.[book],route,scenario,cost,book))) return null
  return pair.strategy.points.every((p,i) => p.at === pair.hold.points[i].at) ? pair : null
}
