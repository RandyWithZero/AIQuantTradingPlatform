import {currency,hundredths} from './state.mjs'

export const markets = ['US-S','HK-S']
const exact = (value,keys) => value && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value,k))
const bounded = (n,max) => Number.isSafeInteger(n) && n >= 0 && n <= max

export function validInputs(config) {
  return !!exact(config,markets) && markets.every(id => {
    const row = config[id]
    return exact(row,['qty','min_move_bps']) && bounded(row.qty,999999999) && row.qty > 0 &&
      (id !== 'HK-S' || row.qty % 100 === 0) && bounded(row.min_move_bps,10000)
  })
}

export function resultRows(data,sent) {
  if (!validInputs(sent) || data?.mode !== 'BACKTEST' || !validInputs(data.config) ||
      !Array.isArray(data.metrics) || data.metrics.length !== markets.length) throw new Error('backtest')
  return markets.map((id,i) => {
    const input = data.config[id]
    const m = data.metrics[i]
    if (input.qty !== sent[id].qty || input.min_move_bps !== sent[id].min_move_bps ||
        m?.route !== id || m.currency !== currency[id] || m.strategy !== 'trend-2-v1' ||
        (m.net_minor !== null && !Number.isSafeInteger(m.net_minor)) ||
        (m.return_bps !== null && !Number.isSafeInteger(m.return_bps)) ||
        (m.net_minor === null) !== (m.return_bps === null) ||
        !Number.isSafeInteger(m.fees_minor) || m.fees_minor < 0 ||
        (m.max_drawdown_bps !== null && (!Number.isSafeInteger(m.max_drawdown_bps) || m.max_drawdown_bps < 0)) ||
        !Number.isSafeInteger(m.closed_trades) || m.closed_trades < 0 ||
        (m.closed_trades === 0 ? m.win_rate_bps !== null : !bounded(m.win_rate_bps,10000)))
      throw new Error('backtest row')
    const percent = n => n === null ? '—' : hundredths(n)+'%'
    return [id,m.currency,hundredths(m.net_minor),percent(m.return_bps),
      hundredths(m.fees_minor),percent(m.max_drawdown_bps),m.closed_trades,
      m.win_rate_bps === null ? '' : percent(m.win_rate_bps)]
  })
}

export async function runBacktest(config,signal) {
  if (location.origin !== 'http://127.0.0.1:8765' || !validInputs(config)) throw new Error('scope')
  const response = await fetch('/api/backtest',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config),
    signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
  })
  if (response.status !== 200) throw new Error('backtest')
  return resultRows(await response.json(),config)
}
