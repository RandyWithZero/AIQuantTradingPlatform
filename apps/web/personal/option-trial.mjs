import rules from '../../../contracts/market-v2/rules.json' with {type:'json'}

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

// Resolve each UTC quote against the option calendar, including DST and short days.
function sessionCheck(route) {
  const contract = rules.contracts[route]
  const calendar = rules.calendars[contract.calendar_id]
  const local = new Intl.DateTimeFormat('en-US',{
    timeZone:calendar.zone,year:'numeric',month:'2-digit',day:'2-digit',
    hour:'2-digit',minute:'2-digit',hourCycle:'h23',
  })
  return (stamp,[date,start]) => {
    const instant = new Date(stamp)
    check(stamp.length === 24 && instant.toISOString() === stamp &&
      stamp < contract.terms.last_trade_at && stamp < contract.terms.expires_at)
    const parts = Object.fromEntries(local.formatToParts(instant).map(p => [p.type,p.value]))
    const day = [parts.year,parts.month,parts.day].join('-')
    const clock = parts.hour+':'+parts.minute
    check(date === day && day >= contract.terms.effective_date &&
      calendar.sessions[calendar.days[day]]?.some(([from,to]) => start === from && from <= clock && clock < to))
  }
}

export function readTrial(data,route) {
  check(terms.has(route) && data?.route === route && data.environment === 'SIMULATOR' &&
    data.account_id === 'A' && data.live_enabled === false && data.allow_options === false &&
    data.status === 'OPTIONS_DISABLED' && data.initial_cash_minor === 1000000)
  const [currency,multiplier,shares,tick] = terms.get(route)
  check(data.currency === currency && data.multiplier === multiplier && data.shares_per_contract === shares)
  const price = n => Number.isSafeInteger(n) && n > 0 && n <= 999999999 && n % tick === 0
  check(Array.isArray(data.segments) && data.segments.length > 0)
  const checkSession = sessionCheck(route)
  let cash = data.initial_cash_minor, fees = 0, open = false, lastQuote = '', lastSession = ''
  for (const row of data.segments) {
    const {session,quote_ids:ids,outcome,entry_minor:entry,exit_minor:exit} = row
    check(!open && Array.isArray(ids) && counts.get(outcome)?.includes(ids.length))
    if (!ids.length) check(session === null && data.segments.length === 1)
    else {
      check(Array.isArray(session) && session.length === 2 &&
        typeof session[0] === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(session[0]) &&
        typeof session[1] === 'string' &&
        session.join(' ') > lastSession)
      lastSession = session.join(' ')
    }
    for (const id of ids) {
      check(typeof id === 'string' && id.startsWith(route+'/') && id > lastQuote)
      checkSession(id.slice(route.length+1),session)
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
