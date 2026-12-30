import {currency,validConfig} from './state.mjs'

const utc = value => typeof value === 'string' && Number.isFinite(Date.parse(value)) &&
  new Date(value).toISOString() === value

// Only the saved configuration is comparable. Neither the simulator ledger
// nor its original opening decision is evidence for this independent run.
export function readReplay(data,saved) {
  const expected = {min_move_bps:0,...saved}
  if (!validConfig(saved) || data?.mode !== 'STRATEGY_REPLAY' || !validConfig(data.config) ||
      !Object.keys(expected).every(key => data.config[key] === expected[key]))
    throw new Error('replay settings')

  const {route,model,min_move_bps,qty} = expected
  const {first_frame:frame,outcome,reason,end_reason,end_at,end_price_minor,shares,fees_minor,net_minor} = data
  const price = value => Number.isSafeInteger(value) && value > 0 && (route !== 'HK-S' || value % 5 === 0)
  if (frame?.route !== route || frame.currency !== currency[route] || frame.model !== model ||
      frame.min_move_bps !== min_move_bps || !utc(frame.at) || !utc(end_at) || Date.parse(end_at) <= Date.parse(frame.at) ||
      !price(frame.price_minor) || !price(frame.reference_minor) || !price(end_price_minor))
    throw new Error('replay quotes')

  const filled = outcome === 'FILLED'
  if (!['FILLED','REJECTED','HOLD'].includes(outcome) ||
      frame.action !== (outcome === 'HOLD' ? 'HOLD' : 'BUY') ||
      reason !== (outcome === 'REJECTED' ? 'LIMIT_EXCEEDED' : null) ||
      (end_reason !== 'COMPLETE' && !(filled && end_reason === 'STOP_LOSS')) ||
      shares !== (filled ? qty : 0) || !Number.isSafeInteger(fees_minor) || !Number.isSafeInteger(net_minor) ||
      (filled ? fees_minor <= 0 : fees_minor !== 0 || net_minor !== 0))
    throw new Error('replay outcome')
  return data
}

export async function loadReplay(saved,signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const response = await fetch('/api/strategy-replay',{
    signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
  })
  if (response.status !== 200) throw new Error('replay unavailable')
  return readReplay(await response.json(),saved)
}
