import {cashChange,currency,hundredths,utc} from './state.mjs'

export const markets = ['US-S','HK-S']
const exact = (value,keys) => value && typeof value === 'object' && !Array.isArray(value) &&
  Object.keys(value).length === keys.length && keys.every(k => Object.hasOwn(value,k))
const bounded = (n,max) => Number.isSafeInteger(n) && n >= 0 && n <= max

// The controller publishes readState-validated snapshots. Never read the
// editable strategy form or forward the account, model or risk settings.
// A lost exit receipt can remain unknown after exitPending has been cleared
// by reconciliation. Other unknown actions have no such evidence.
export function confirmedInputs({data,readError,action,outcome,exitPending}) {
  if (!data || readError || exitPending || outcome === 'pending' || outcome === 'scope' ||
      (outcome === 'unknown' && action !== 'exit') || data.status === 'REVIEW' ||
      (data.status === 'STOPPED' && data.allowed_actions.length) ||
      data.orders.some(order => !['FILLED','REJECTED'].includes(order.status)) ||
      data.accounts.some(a => a.reserved_minor || a.reserved_shares)) return null
  const {route,qty} = data.config
  const legacy = !Object.hasOwn(data.config,'min_move_bps')
  return {route,legacy,inputs:{qty,min_move_bps:legacy ? 0 : data.config.min_move_bps}}
}

export function validInputs(config) {
  return !!exact(config,markets) && markets.every(id => {
    const row = config[id]
    return exact(row,['qty','min_move_bps']) && bounded(row.qty,999999999) && row.qty > 0 &&
      (id !== 'HK-S' || row.qty % 100 === 0) && bounded(row.min_move_bps,10000)
  })
}

// The fixed tape has at most one round trip, with 100 minor units per fill.
function validBuyMetrics(m) {
  if (typeof m.buy_outcome !== 'string' || !m.buy_outcome.trim()) return false
  const bought = m.buy_outcome === 'FILLED'
  // The tape starts flat and has no other cash flows. Missing marks stay unknown.
  if (!bought && [m.net_minor,m.return_bps,m.max_drawdown_bps].some(value => value !== null && value !== 0))
    return false
  if (m.closed_trades === 0)
    return m.fees_minor === (bought ? 100 : 0) && m.win_rate_bps === null
  return m.closed_trades === 1 && bought && m.fees_minor === 200
}

function matchesBps(amount,base,bps) {
  if (!Number.isSafeInteger(bps)) return false
  // Match round(Fraction(...)) without division. Only an even result can be exactly half a bp away.
  const denominator = BigInt(base)
  const reported = BigInt(bps)
  const delta = BigInt(amount)*10000n - reported*denominator
  const twiceError = 2n * (delta < 0n ? -delta : delta)
  return twiceError < denominator || (twiceError === denominator && reported % 2n === 0n)
}

// Only the U3/H3 quote can fill a buy. Use its availability time from micro.sample.
const buyQuoteTimes = {
  'US-S':'2026-03-06T14:32:01.002Z',
  'HK-S':'2026-01-05T05:00:01.002Z',
}

// Fixed U4/U5 and H4/H5 sampling slots in micro.sample, even when a mark is missing.
const drawdownTimes = {
  'US-S':['2026-03-06T14:33:00.002Z','2026-03-06T14:33:01.002Z'],
  'HK-S':['2026-01-05T05:01:00.002Z','2026-01-05T05:01:01.002Z'],
}

function validEquity(m) {
  const {initial_minor:initial,drawdown_points:points,net_minor:net,return_bps,max_drawdown_bps} = m
  if (!Number.isSafeInteger(initial) || initial <= 0 || !Array.isArray(points) || points.length !== 2) return false
  for (const [i,point] of points.entries()) {
    if (point?.at !== drawdownTimes[m.route][i]) return false
    const value = point.equity_minor
    if (value !== null && (!Number.isSafeInteger(value) || value < 0 ||
        (m.buy_outcome !== 'FILLED' && value !== initial))) return false
  }
  const [bar,quote] = points.map(point => point.equity_minor)
  if (quote === null) return net === null && return_bps === null && max_drawdown_bps === null
  if (net !== quote-initial || !matchesBps(net,initial,return_bps)) return false
  if (bar === null) return max_drawdown_bps === null
  // With just two marks, a higher bar resets the peak without a preceding loss.
  const peak = Math.max(initial,bar)
  return matchesBps(peak-Math.min(bar,quote),peak,max_drawdown_bps)
}

function validTrades(m,qty) {
  const {initial_minor,trades} = m
  if (!Array.isArray(trades) || trades.length !== (m.buy_outcome === 'FILLED' ? 1+m.closed_trades : 0)) return false
  for (const [i,trade] of trades.entries()) {
    if (trade?.side !== (i === 0 ? 'BUY' : 'SELL') || trade.qty !== qty ||
        !utc(trade.at) || !Number.isSafeInteger(trade.price_minor) || trade.price_minor <= 0 ||
        trade.fee_minor !== 100) return false
  }
  const [buy,sell] = trades
  if (!buy) return true
  if (buy.at !== buyQuoteTimes[m.route]) return false
  const purchase = cashChange(buy)
  if (BigInt(initial_minor)+purchase < 0n) return false
  if (!sell) return true
  // On this tape the final bar signals the sale and only the last quote can fill it.
  const [bar,quote] = m.drawdown_points
  if (bar.equity_minor === null || quote.equity_minor === null || sell.at !== quote.at) return false
  // Cross-check the closed round trip only. Display the reported net unchanged.
  const net = purchase+cashChange(sell)
  return Date.parse(sell.at) > Date.parse(buy.at) && m.win_rate_bps === (net > 0n ? 10000 : 0) &&
    net === BigInt(m.net_minor)
}

export function resultRows(data,sent) {
  if (!validInputs(sent) || data?.mode !== 'BACKTEST' || !validInputs(data.config) ||
      !Array.isArray(data.metrics) || data.metrics.length !== markets.length) throw new Error('backtest')
  return markets.map((id,i) => {
    const input = data.config[id]
    const m = data.metrics[i]
    if (input.qty !== sent[id].qty || input.min_move_bps !== sent[id].min_move_bps ||
        m?.route !== id || m.currency !== currency[id] || m.strategy !== 'trend-2-v1' ||
        !validEquity(m) || !validBuyMetrics(m) || !validTrades(m,input.qty))
      throw new Error('backtest row')
    return m
  })
}

// Keep the code until render so a language change needs no new backtest.
export function displayRows(rows,t) {
  function buyLabel(code) {
    switch (code) {
      case 'FILLED': return t('backtestBought')
      case 'NOT_TRIGGERED': return t('backtestNoSignal')
      case 'CASH': return t('backtestCash')
      case 'DEPTH': return t('backtestDepth')
      default: return t('backtestUnfilled')
    }
  }
  const percent = n => n === null ? '—' : hundredths(n)+'%'
  return rows.map(m => [m.route,m.currency,buyLabel(m.buy_outcome),hundredths(m.net_minor),
    percent(m.return_bps),hundredths(m.fees_minor),percent(m.max_drawdown_bps),m.closed_trades,
    m.win_rate_bps === null ? '' : percent(m.win_rate_bps)])
}

export function equityRows(m,t) {
  const [bar,quote] = m.drawdown_points
  const money = value => value === null ? '—' : hundredths(value)+' '+m.currency
  return [
    [t('backtestInitial'),money(m.initial_minor)],
    [t('backtestLastBar'),money(bar.equity_minor),bar.at],
    [t('backtestLastQuote'),money(quote.equity_minor),quote.at],
  ]
}

export function tradeRows(m,t) {
  return m.trades.map(trade => [trade.side === 'BUY' ? t('buy') : t('sell'),trade.qty,trade.at,
    hundredths(trade.price_minor)+' '+m.currency,hundredths(trade.fee_minor)+' '+m.currency])
}

const failureReasons = ['RUNNING','STATUS_UNAVAILABLE','DEPENDENCY_UNAVAILABLE','RECONCILIATION_FAILED']

export class BacktestEngineUnavailable extends Error {
  constructor(reason) {
    super('BACKTEST_ENGINE_UNAVAILABLE')
    this.reason = failureReasons.includes(reason) ? reason : null
  }
}

// The rejection describes the service check. A later poll can change the guidance.
export function backtestFailure(reason,status,t) {
  switch (reason) {
    case 'RUNNING':
      if (status === 'PAUSED') return t('backtestNowPaused')
      if (status === 'RUNNING') return t('backtestRunningError')
      return t('backtestVerifyStatus')
    case 'STATUS_UNAVAILABLE': return t('backtestStatusError')
    case 'DEPENDENCY_UNAVAILABLE': return t('backtestDependencyError')
    case 'RECONCILIATION_FAILED': return t('backtestReconciliationError')
    default: return t('backtestError')
  }
}

export async function readBacktest(response,config) {
  if (response.status === 503) {
    const body = await response.json()
    if (body?.error === 'BACKTEST_ENGINE_UNAVAILABLE') throw new BacktestEngineUnavailable(body.reason)
  }
  if (response.status !== 200) throw new Error('backtest')
  const data = await response.json()
  const rows = resultRows(data,config)
  // Optional for older reports. Only the service identifies the engine used for both markets.
  const {engine} = data
  const known = Object.hasOwn(data,'engine') && exact(engine,['name','version']) &&
    engine.name === 'bt' && engine.version === '1.4.1'
  return {rows,engine:known ? engine : null}
}

export async function runBacktest(config,signal) {
  if (location.origin !== 'http://127.0.0.1:8765' || !validInputs(config)) throw new Error('scope')
  const response = await fetch('/api/backtest',{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config),
    signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
  })
  return readBacktest(response,config)
}
