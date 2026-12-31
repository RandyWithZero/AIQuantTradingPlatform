// Adapted from #39 (6814f885), option_replay/history.mjs. Validate the whole
// #38 report and the personal service's stress points before selecting a market.
const calls = ['POSITION','PENDING','CANCEL','EXERCISE']
const puts = ['POSITION','PENDING','CANCEL','ASSIGNMENT','REVERSE',
  'ASSIGNMENT','OBSERVE','EXPIRY','LAPSE']
const layout = [
  ['US-C','USD',calls,1,100,100,1000], ['US-P','USD',puts,3,37,75,1200],
  ['HK-C','HKD',calls,2,50,50,2000], ['HK-P','HKD',puts,3,40,60,1800],
]
const fields = ['qty','remaining','cash_before_minor','cash_delta_minor','cash_minor',
  'shares_before','shares_delta','shares']
const utc = at => typeof at === 'string' && Number.isFinite(Date.parse(at)) &&
  new Date(at).toISOString() === at

function matchesStress({contract_id,currency,contracts,terms,events,status,stress}) {
  if (stress?.contract_id !== contract_id || stress.currency !== currency || stress.status !== status ||
      stress.contracts !== contracts || stress.multiplier !== terms.multiplier ||
      stress.shares_per_contract !== terms.deliverable.qty || !Number.isSafeInteger(stress.net_shares) ||
      !Array.isArray(stress.points) || stress.points.length !== 2) return false

  // The checked history already includes premiums and reversals. Verify the
  // service marks against its deltas without publishing calculated values.
  const net = BigInt(events.at(-1).shares) - BigInt(events[0].shares_before)
  const cash = BigInt(events.at(-1).cash_minor) - BigInt(events[0].cash_before_minor)
  return BigInt(stress.net_shares) === net && [9n,11n].every((factor,i) => {
    const point = stress.points[i]
    return Number.isSafeInteger(point?.spot_minor) && Number.isSafeInteger(point.pnl_minor) &&
      BigInt(point.spot_minor) * 10n === BigInt(terms.strike_minor) * factor &&
      BigInt(point.pnl_minor) === cash + net * BigInt(point.spot_minor)
  })
}

function matchesDelivery(row,previous,terms) {
  const {kind,qty,remaining,shares_delta,cash_delta_minor} = row
  if (kind === 'ASSIGNMENT' || kind === 'EXERCISE') {
    // Both the short puts and the long calls in this replay receive shares.
    return qty > 0 && qty <= previous.remaining && remaining === previous.remaining - qty &&
      shares_delta === qty * terms.deliverable.qty && cash_delta_minor === -shares_delta * terms.strike_minor
  }
  if (kind === 'REVERSE') {
    return remaining === previous.remaining + qty &&
      shares_delta === -previous.shares_delta && cash_delta_minor === -previous.cash_delta_minor
  }
  if (shares_delta !== 0) return false
  if (kind === 'POSITION') return remaining === qty
  if (cash_delta_minor !== 0) return false
  if (kind === 'LAPSE') return qty === previous.remaining && remaining === 0
  return remaining === previous.remaining
}

function complete(contract,[id,currency,kinds,count,multiplier,delivery,strike]) {
  const market = id.slice(0,2)
  const terms = contract?.terms
  if (contract?.contract_id !== id || contract.market !== market || contract.currency !== currency ||
      contract.status !== 'OPTIONS_DISABLED' || contract.contracts !== count ||
      contract.side !== (kinds === calls ? 'BUY' : 'SELL') ||
      contract.exercise_style !== 'EXPLICIT_ONLY' || contract.settlement !== 'SHARES_AT_STRIKE' ||
      terms?.right !== (kinds === calls ? 'CALL' : 'PUT') || terms.underlying !== market+'-S' ||
      terms.series !== (kinds === calls ? 'STANDARD' : 'ADJUSTED') ||
      terms.strike_minor !== strike || terms.strike_unit !== 'SHARE' ||
      typeof terms.effective_date !== 'string' || !utc(terms.effective_date+'T00:00:00.000Z') ||
      !utc(terms.last_trade_at) || !utc(terms.expires_at) || terms.last_trade_at > terms.expires_at ||
      terms.multiplier !== multiplier || terms.deliverable?.contract_id !== terms.underlying ||
      terms.deliverable.unit !== 'SHARE' || terms.deliverable.qty !== delivery ||
      !Array.isArray(contract.events) || contract.events.length !== kinds.length) return false
  return kinds.every((kind,i) => {
    const row = contract.events[i]
    const previous = contract.events[i-1]
    const target = kind === 'CANCEL' ? id+'/2' : kind === 'REVERSE' ? id+'/4' : null
    const reversal = kind === 'ASSIGNMENT' && i === 3 ? id+'/5' : null
    return row?.event_id === id+'/'+(i+1) && row.kind === kind &&
      row.target === target && row.reversed_by === reversal && utc(row.at) &&
      fields.every(key => Number.isSafeInteger(row[key])) &&
      BigInt(row.cash_before_minor) + BigInt(row.cash_delta_minor) === BigInt(row.cash_minor) &&
      BigInt(row.shares_before) + BigInt(row.shares_delta) === BigInt(row.shares) &&
      row.qty >= 0 && row.remaining >= 0 && (kind !== 'EXPIRY' || row.at === terms.expires_at) &&
      (previous ? row.at > previous.at && row.cash_before_minor === previous.cash_minor &&
        row.shares_before === previous.shares : row.qty === count) &&
      (!target || row.qty === previous.qty) && matchesDelivery(row,previous,terms)
  }) && contract.events.at(-1).remaining === 0 && matchesStress(contract)
}

export function readContracts(data) {
  if (data?.environment !== 'SIMULATOR' || data.account_id !== 'A' ||
      data.live_enabled !== false || data.allow_options !== false ||
      !Array.isArray(data.contracts) || data.contracts.length !== layout.length ||
      !layout.every((spec,i) => complete(data.contracts[i],spec))) throw new Error('invalid replay')
  return data.contracts
}

export async function loadReplay(signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const response = await fetch('/api/option-replay',{
    method:'GET',signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
  })
  if (response.status !== 200) throw new Error('replay unavailable')
  return readContracts(await response.json())
}
