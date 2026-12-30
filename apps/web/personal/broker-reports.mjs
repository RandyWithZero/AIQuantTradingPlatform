import {hundredths} from './state.mjs'

export const sources = ['IBKR','TIGER']
// Fixed market-v2 bindings. Never infer a deliverable from the pricing multiplier.
const stocks = [
  // Price tick in local cents, shares per lot.
  ['US-S','SYNTH','USD',1,1],
  ['HK-S','HK_SYNTH','HKD',5,100],
]
const options = [
  ['US-C','SYNTH-C10','USD',100,100],
  ['US-P','SYNTH-P12A','USD',37,75],
  ['HK-C','HK_SYNTH-C20','HKD',50,50],
  ['HK-P','HK_SYNTH-P18A','HKD',40,60],
]
const natural = n => Number.isSafeInteger(n) && n >= 0
const positive = n => natural(n) && n > 0

function rows(items,bindings,values) {
  if (!Array.isArray(items) || items.length !== bindings.length) throw new Error('incomplete reports')
  return bindings.map(([id,instrument,unit,...terms]) => {
    const row = items.find(item => item?.contract_id === id)
    if (row?.instrument_id !== instrument || row.currency !== unit) throw new Error('report binding')
    return [row.contract_id,row.instrument_id,row.currency,...values(row,...terms)]
  })
}

function stockUnit(n,step,minimum) {
  return Number.isSafeInteger(n) && n >= minimum && n <= 999_999_999 && n % step === 0
}

function stockValues(row,tick,lot) {
  // The desk contract projects only matched BUY samples. Compare integer
  // cents per share before formatting, without adding the order fee.
  const {match_status,limit_minor,fill_price_minor,filled_shares,position_shares,fee_minor} = row
  if (Object.keys(row).length !== 9 || match_status !== 'MATCHED' ||
      !stockUnit(limit_minor,tick,1) || !stockUnit(fill_price_minor,tick,1) || fill_price_minor > limit_minor ||
      !stockUnit(filled_shares,lot,1) || !stockUnit(position_shares,lot,0) || !stockUnit(fee_minor,1,0))
    throw new Error('stock report')
  return [match_status,hundredths(limit_minor),hundredths(fill_price_minor),
    filled_shares,position_shares,hundredths(fee_minor)]
}

function optionValues(row,multiplier,perContract) {
  if (row.status !== 'OPTIONS_DISABLED' || !positive(row.contracts) ||
      row.multiplier !== multiplier || row.shares_per_contract !== perContract ||
      !positive(row.deliverable_shares) || row.contracts*perContract !== row.deliverable_shares)
    throw new Error('option report')
  return [row.contracts,row.multiplier,row.shares_per_contract,row.deliverable_shares]
}

export function reportRows(data) {
  if (data?.synthetic !== true || data.connected !== false || data.live_enabled !== false ||
      data.allow_options !== false || !Array.isArray(data.sources) || data.sources.length !== sources.length)
    throw new Error('report scope')
  return Object.fromEntries(sources.map(id => {
    const group = data.sources.find(item => item?.source === id)
    return [id,{
      stocks:rows(group?.stocks,stocks,stockValues),
      options:rows(group?.options,options,optionValues),
    }]
  }))
}

async function readReports(signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const response = await fetch('/api/broker-reports',{
    method:'GET',signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
  })
  if (response.status !== 200) throw new Error('reports unavailable')
  return response.json()
}

// One explicit read replaces both samples. Neither source selection nor locale triggers a read.
export function reportReader(paint,read = readReports) {
  let active = null
  async function load() {
    if (active) return
    const request = new AbortController()
    active = request
    paint({pending:true})
    const timeout = setTimeout(() => request.abort(),5000)
    try {
      const data = await read(request.signal)
      request.signal.throwIfAborted()
      paint({reports:reportRows(data)})
    } catch {
      if (active === request) paint({failed:true})
    } finally {
      clearTimeout(timeout)
      if (active === request) active = null
    }
  }
  function cancel() {
    active?.abort()
    active = null
  }
  return {load,cancel}
}
