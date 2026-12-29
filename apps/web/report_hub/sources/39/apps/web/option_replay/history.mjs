// This view accepts only the four fixed histories. No ledger arithmetic here.
const calls = ['POSITION', 'PENDING', 'CANCEL', 'EXERCISE']
const puts = ['POSITION', 'PENDING', 'CANCEL', 'ASSIGNMENT', 'REVERSE',
  'ASSIGNMENT', 'OBSERVE', 'EXPIRY', 'LAPSE']
const layout = [
  ['US-C', 'USD', calls], ['US-P', 'USD', puts],
  ['HK-C', 'HKD', calls], ['HK-P', 'HKD', puts],
]
const fields = ['qty', 'remaining', 'cash_before_minor', 'cash_delta_minor', 'cash_minor',
  'shares_before', 'shares_delta', 'shares']

function complete(contract, [id, currency, kinds]) {
  const terms = contract?.terms
  if (contract?.contract_id !== id || contract.market !== id.slice(0,2) ||
      contract.currency !== currency || contract.status !== 'OPTIONS_DISABLED' ||
      contract.side !== (kinds === calls ? 'BUY' : 'SELL') ||
      terms?.right !== (kinds === calls ? 'CALL' : 'PUT') ||
      terms.deliverable?.unit !== 'SHARE' ||
      ![contract.contracts, terms.multiplier, terms.deliverable.qty].every(n => Number.isSafeInteger(n) && n > 0) ||
      !Array.isArray(contract.events) || contract.events.length !== kinds.length) return false
  return kinds.every((kind,i) => {
    const row = contract.events[i]
    const target = kind === 'CANCEL' ? id+'/2' : kind === 'REVERSE' ? id+'/4' : null
    const reversal = kind === 'ASSIGNMENT' && i === 3 ? id+'/5' : null
    return row?.event_id === id+'/'+(i+1) && row.kind === kind &&
      row.target === target && row.reversed_by === reversal &&
      typeof row.at === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(row.at) &&
      fields.every(key => Number.isSafeInteger(row[key]))
  })
}

export function readContracts(raw) {
  let data
  try { data = JSON.parse(raw) } catch { return null }
  if (data?.environment !== 'SIMULATOR' || data.account_id !== 'A' ||
      data.live_enabled !== false || data.allow_options !== false ||
      !Array.isArray(data.contracts) || data.contracts.length !== layout.length) return null
  return layout.every((spec,i) => complete(data.contracts[i], spec)) ? data.contracts : null
}
