// CLI and report use the same comparison. Never trust a stored verdict.
export const routes = ['US-S','HK-S']
export const books = ['strategy','hold']
export const paths = ['first','second','resumed']
const fields = ['event','at','signal','source_hash','reason','basis','trade','cash','shares','fees','equity']
const digest = value => typeof value === 'string' && /^[0-9a-f]{64}$/.test(value)
const integer = Number.isSafeInteger
const utc = value => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)

// #46 emits only integer numbers in this experiment. Reading a float as a
// Number would erase the distinction between 10 and 10.0. Keep noncanonical
// tokens intact for both the ordered comparison and the CLI's JSON output.
export function parseComparison(raw) {
  if (typeof JSON.rawJSON !== 'function' || typeof JSON.isRawJSON !== 'function')
    throw new Error('Raw JSON numbers unavailable')
  return JSON.parse(raw, (_key,value,context) => {
    if (typeof value !== 'number') return value
    if (typeof context?.source !== 'string') throw new Error('Missing JSON number source')
    return integer(value) && String(value) === context.source ? value : JSON.rawJSON(context.source)
  })
}

function difference(a,b,key) {
  // Check even the baseline against itself, including nested trade and basis
  // fields. An invalid token in all three runs is still invalid.
  if (JSON.isRawJSON(a) || JSON.isRawJSON(b)) return key
  if (a === b && (a === null || typeof a !== 'object')) return null
  if (!a || !b || typeof a !== 'object' || typeof b !== 'object' ||
      Array.isArray(a) !== Array.isArray(b)) return key
  for (const child of new Set([...Object.keys(a),...Object.keys(b)])) {
    const diff = difference(a[child],b[child],key+'.'+child)
    if (diff) return diff
  }
  return null
}

// Shared mistakes must not pass just because all three runs agree.
function invalid(p,i,route,gap,book,previous) {
  const missing = gap && i === 4
  const size = route === 'US-S' ? 10 : 100
  const sale = book === 'strategy' && i === 7
  if (p.event !== route[0]+(i+1)) return 'event'
  if (!utc(p.at) || (previous && p.at <= previous.at)) return 'at'
  if (p.reason !== (missing ? 'MISSING' : null)) return 'reason'
  if (missing ? p.source_hash !== null : !digest(p.source_hash)) return 'source_hash'
  if (missing ? p.equity !== null : !integer(p.equity)) return 'equity'
  if (p.signal !== (i === 1 ? size : book === 'strategy' && i === 6 ? 0 : null)) return 'signal'
  if (!Array.isArray(p.basis) || p.basis.length !== [1,2,0,0,0,1,2,0,0][i] ||
      p.basis.some((e,j) => e?.id !== route[0]+(i+2-p.basis.length+j) ||
        !utc(e.source) || !utc(e.received) || !utc(e.available) || !integer(e.price))) return 'basis'
  const fill = p.trade
  if (i === 2 || sale) {
    if (fill?.shares !== (sale ? -size : size) || fill.quote !== p.event ||
        fill.signal !== previous.event || fill.at !== p.at || fill.fee !== 100 ||
        ![fill.price,fill.spread,fill.slippage].every(integer)) return 'trade'
  } else if (fill !== null) return 'trade'
  if (p.fees !== (previous?.fees ?? 0) + (fill?.fee ?? 0)) return 'fees'
  if (p.shares !== (previous?.shares ?? 0) + (fill?.shares ?? 0)) return 'shares'
  const balance = previous?.cash ?? 1000000
  if (!integer(p.cash) || p.cash !== (fill ? fill.cash : balance) ||
      (fill && p.cash !== balance - fill.shares * fill.price - fill.fee)) return 'cash'
  return null
}

export function compare(data,route,mode,book,cost=1,display) {
  if (cost !== 1) return {state:'other'}
  const gap = mode === 'gap'
  const key = route+'/'+(gap ? 'missing-open' : 'full')
  const input = data?.plan?.inputs?.[key]
  const group = data?.groups?.[key+'/'+book]
  if (!routes.includes(route) || !books.includes(book) || !['gap','full'].includes(mode) ||
      data?.plan?.dataset !== 'overnight-v1' || data.plan.cost?.multiple !== 1 ||
      data.plan.scope !== 'SYNTHETIC_ONLY' || data.plan.initial_cash_minor !== 1000000 ||
      data.plan.initial_shares !== 0 || data.plan.cost.fee_minor_per_fill !== 100 ||
      data.plan.attempts !== 2 || data.plan.strategy !== 'trend-2-v1' ||
      input?.events !== (gap ? 8 : 9) || !digest(input.sha256) || group?.input !== input.sha256)
    return {state:'missing'}
  for (let i=0; i<9; ++i) {
    const point = route[0]+(i+1)
    for (const path of paths) {
      if (!Array.isArray(group[path]) || !group[path][i]) return {state:'missing',point,path,field:'row'}
    }
    const row = group.first[i]
    for (const key of fields) {
      for (const path of paths) {
        const actual = group[path][i]
        if (!Object.hasOwn(actual,key)) return {state:'missing',point,path,field:key}
        if (key === 'signal' && actual.signal !== null && !integer(actual.signal))
          return {state:'diff',point,path,field:key}
        const field = difference(row[key],actual[key],key)
        if (field) return {state:'diff',point,path,field}
      }
    }
    const field = invalid(row,i,route,gap,book,group.first[i-1])
    if (field) return {state:'diff',point,path:'first',field}
    if (display !== undefined) {
      const cell = display?.points?.[i]
      if (!cell || display.points.length !== 9) return {state:'missing',point,path:'report',field:'row'}
      for (const [name,value] of Object.entries({id:row.event,at:row.at,
        equity:money(row.equity),fees:money(row.fees)})) {
        if (cell[name] !== value) return {state:'diff',point,path:'report',field:name}
      }
    }
  }
  for (const path of paths) {
    if (group[path].length !== 9) return {state:'diff',point:route[0]+'10',path,field:'row'}
  }
  return {state:'match'}
}

// Compare minor units with the original report strings, without filling a gap.
function money(value) {
  if (value === null) return 'NA'
  const digits = String(Math.abs(value)).padStart(3,'0')
  return (value < 0 ? '-' : '') + digits.slice(0,-2) + '.' + digits.slice(-2)
}
