// The fixed synthetic contracts have different premium and delivery units.
const terms = new Map([
  ['US-C',['USD',100,100,5]], ['US-P',['USD',37,75,5]],
  ['HK-C',['HKD',50,50,2]], ['HK-P',['HKD',40,60,2]],
])
const counts = new Map([
  ['INSUFFICIENT_DATA',[0,1]], ['NOT_TRIGGERED',[2]], ['NO_ENTRY',[2]],
  ['INSUFFICIENT_CASH',[3]], ['OPEN',[3]], ['OPEN_FEE_SHORTFALL',[4]], ['CLOSED',[4]],
])

function check(valid) {
  if (!valid) throw new Error('Invalid option trial')
}

export function readTrial(data,route) {
  check(terms.has(route) && data?.route === route && data.environment === 'SIMULATOR' &&
    data.account_id === 'A' && data.live_enabled === false && data.allow_options === false &&
    data.status === 'OPTIONS_DISABLED' && data.initial_cash_minor === 1000000)
  const [currency,multiplier,shares,tick] = terms.get(route)
  check(data.currency === currency && data.multiplier === multiplier && data.shares_per_contract === shares)
  const price = n => Number.isSafeInteger(n) && n > 0 && n <= 999999999 && n % tick === 0
  check(Array.isArray(data.segments) && data.segments.length > 0)
  let cash = data.initial_cash_minor, fees = 0, open = false, lastQuote = '', lastSession = ''
  for (const row of data.segments) {
    const {session,quote_ids:ids,outcome,entry_minor:entry,exit_minor:exit} = row
    check(!open && Array.isArray(ids) && counts.get(outcome)?.includes(ids.length))
    if (!ids.length) check(session === null && data.segments.length === 1)
    else {
      check(Array.isArray(session) && session.length === 2 &&
        typeof session[0] === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(session[0]) &&
        (session[1] === '09:35' || (currency === 'HKD' && session[1] === '13:05')) &&
        session.join(' ') > lastSession)
      lastSession = session.join(' ')
    }
    for (const id of ids) {
      check(typeof id === 'string' && id.startsWith(route+'/') && id > lastQuote &&
        new Date(id.slice(5)).toISOString() === id.slice(5))
      lastQuote = id
    }
    const closed = outcome === 'CLOSED'
    open = outcome === 'OPEN' || outcome === 'OPEN_FEE_SHORTFALL'
    const bought = closed || open
    check((bought ? price(entry) : entry === null) && (closed ? price(exit) : exit === null))
    const opening = cash
    if (bought) cash -= entry * multiplier + 100
    check(cash >= 0)
    if (closed) cash += exit * multiplier - 100
    check(cash >= 0 && Number.isSafeInteger(cash) && row.cash_minor === cash &&
      row.fees_minor === (closed ? 200 : bought ? 100 : 0) && row.net_minor === (open ? null : cash - opening))
    fees += row.fees_minor
  }
  check(data.open_contracts === Number(open) && data.fees_minor === fees && data.cash_minor === cash &&
    data.net_minor === (open ? null : cash - data.initial_cash_minor))
  return data
}
