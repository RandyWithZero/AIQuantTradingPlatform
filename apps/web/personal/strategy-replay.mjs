import {currency,validConfig} from './state.mjs'

const openingMinor = 1_000_000n // Fixed per-currency replay capital, backend/core/personal.py

// Fixed synthetic observations in backend/backtest/personal.py. Check the
// reported valuation against the tape without predicting the model action.
const tapes = {
  'US-S':{minute:'2026-03-09T13:30',reference:990,prices:[1000,1020,990,950,940]},
  'HK-S':{minute:'2026-03-09T05:00',reference:1980,prices:[2000,2040,1980,1900,1880]},
}

// Only the saved configuration is comparable. Neither the simulator ledger
// nor its original opening decision is evidence for this independent run.
export function readReplay(data,saved) {
  const expected = {min_move_bps:0,...saved}
  if (!validConfig(saved) || data?.mode !== 'STRATEGY_REPLAY' || !validConfig(data.config) ||
      !Object.keys(expected).every(key => data.config[key] === expected[key]))
    throw new Error('replay settings')

  const {route,model,min_move_bps,qty} = expected
  const {first_frame:frame,outcome,reason,end_reason,end_at,end_price_minor,shares,fees_minor,net_minor} = data
  const {minute,reference,prices} = tapes[route]
  const at = index => minute+':0'+index+'.000Z'
  if (frame?.route !== route || frame.currency !== currency[route] || frame.model !== model ||
      frame.min_move_bps !== min_move_bps || frame.at !== at(0) ||
      frame.price_minor !== prices[0] || frame.reference_minor !== reference)
    throw new Error('replay quotes')

  const filled = outcome === 'FILLED'
  if (!['FILLED','REJECTED','HOLD'].includes(outcome) ||
      (model === 'hold_only' && outcome !== 'HOLD') ||
      frame.action !== (outcome === 'HOLD' ? 'HOLD' : 'BUY') ||
      reason !== (outcome === 'REJECTED' ? 'LIMIT_EXCEEDED' : null) ||
      shares !== (filled ? qty : 0) || fees_minor !== (filled ? 100 : 0) || !Number.isSafeInteger(net_minor))
    throw new Error('replay outcome')

  // The order cap is gross. The local fill fee enters P&L exactly once.
  const entry = BigInt(frame.price_minor)
  const gross = entry * BigInt(shares)
  if (filled && (shares > expected.max_shares || gross > BigInt(expected.max_order_minor)))
    throw new Error('replay limits')
  if (filled && gross + BigInt(fees_minor) > openingMinor)
    throw new Error('replay cash')

  // Shares cancel from the loss ratio. A first breach on the last tick
  // still takes precedence over normal completion.
  const stop = filled ? prices.findIndex(price =>
    (entry - BigInt(price)) * 10000n >= entry * BigInt(expected.stop_loss_bps)) : -1
  const last = stop < 0 ? prices.length - 1 : stop
  if (end_at !== at(last) || end_price_minor !== prices[last] ||
      end_reason !== (stop < 0 ? 'COMPLETE' : 'STOP_LOSS'))
    throw new Error('replay endpoint')
  if (BigInt(net_minor) !== BigInt(shares) * BigInt(end_price_minor) - gross - BigInt(fees_minor))
    throw new Error('replay net')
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
