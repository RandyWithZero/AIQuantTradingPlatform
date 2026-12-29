// Relay personal demo. Only formatter conversions happen in the browser.
export const currency = {'US-S':'USD','HK-S':'HKD'}
export const actions = ['configure','start','pause','stop','exit']
const integer = Number.isSafeInteger
const natural = n => integer(n) && n >= 0
const positive = n => natural(n) && n > 0
const name = value => typeof value === 'string' && value.trim().length > 0
const utc = value => name(value) && Number.isFinite(Date.parse(value)) &&
  new Date(value).toISOString() === value
const rows = (items,key) => Array.isArray(items) && items.every(item =>
  item && typeof item === 'object' && !Array.isArray(item)) &&
  (!key || new Set(items.map(key)).size === items.length)
const route = value => typeof value === 'string' && Object.hasOwn(currency,value)
const stock = item => route(item.route) && currency[item.route] === item.currency
const local = item => ['USD','HKD'].includes(item.currency)
const nullable = n => n === null || integer(n)
const transaction = row => stock(row) && name(row.order_id) && name(row.strategy) &&
  utc(row.at) && positive(row.qty) && positive(row.price_minor)

export function hundredths(value) {
  if (value === null) return '—'
  if (!integer(value)) throw new RangeError('Invalid minor units')
  const digits = String(Math.abs(value)).padStart(3,'0')
  return (value < 0 ? '−' : '')+digits.slice(0,-2)+'.'+digits.slice(-2)
}

export function metricRow(m,t) {
  const unknown = t('Unknown','未知')
  const percent = value => value === null ? unknown : hundredths(value)+'%'
  return [m.strategy,m.currency,m.net_minor === null ? unknown : hundredths(m.net_minor),
    percent(m.return_bps),hundredths(m.fees_minor),
    m.win_rate_bps === null ? '—' : percent(m.win_rate_bps),percent(m.max_drawdown_bps),
    hundredths(m.realized_minor),m.closed_trades]
}

export function accountView(account,data,t) {
  const id = account.currency === 'USD' ? 'US-S' : 'HK-S'
  // Only committed, priced marks can date a historical valuation.
  const last = data.quotes.filter(q => q.route === id && q.price_minor !== null)
    .sort((a,b) => b.at.localeCompare(a.at))[0]
  const stopped = account.shares > 0 && ['STOPPED','COMPLETE','REVIEW'].includes(data.status)
  return {
    id,
    fields:[
      [t('Total cash','总现金'),hundredths(account.cash_minor)],
      [t('Of which reserved','其中预留'),hundredths(account.reserved_minor)],
      [t('Remaining shares','剩余持仓（股）'),account.shares],
      [t('Of which reserved for sale','其中卖出冻结（股）'),account.reserved_shares],
      [t('Historical quote','历史报价'),last ? hundredths(last.price_minor) : '—'],
    ],
    asOf:last?.at,
    timeLabel:stopped ? t('Last valuation as of','末次估值截至') : t('Quote as of','报价截至'),
    warning:stopped ? t('Position still open. Valuation has stopped. A stop-loss threshold does not cap losses.',
      '尚未平仓，估值已停止。止损阈值不保证损失上限。') : null,
  }
}

export function stopReason(data) {
  if (data?.status !== 'STOPPED') return null
  return data.stop_reason
}

export function stoppedLabel(data,t) {
  switch (stopReason(data)) {
    case 'STOP_LOSS': return t('Stop-loss halt','已止损停机')
    case 'STOP': return confirmed(data,{action:'stop'}) ?
      t('Manual emergency stop','已手动急停') :
      t('Inconsistent state · emergency stop unverified','状态不一致，急停未核实')
    default: return t('Stopped · reason unknown','已停机 · 原因未知')
  }
}

export function validConfig(config) {
  return !!config && config.strategy === 'demo' && config.model === 'offline' &&
    (!Object.hasOwn(config,'min_move_bps') ||
      (natural(config.min_move_bps) && config.min_move_bps <= 10000)) &&
    Object.keys(config).length === (Object.hasOwn(config,'min_move_bps') ? 8 : 7) &&
    route(config.route) && positive(config.qty) &&
    (config.route !== 'HK-S' || config.qty % 100 === 0) &&
    positive(config.max_shares) && positive(config.max_order_minor) &&
    positive(config.stop_loss_bps) && config.stop_loss_bps <= 10000
}

export function readState(data) {
  if (!data || data.environment !== 'SIMULATOR' || data.account_id !== 'A' ||
      data.live_enabled !== false || data.allow_options !== false ||
      !Array.isArray(data.allowed_actions) ||
      !data.allowed_actions.every(action => actions.includes(action))) throw new Error('scope')
  if (!['PAUSED','RUNNING','STOPPED','COMPLETE','REVIEW'].includes(data.status) ||
      ![null,'STOP','STOP_LOSS'].includes(data.stop_reason) ||
      (data.status !== 'STOPPED' && data.stop_reason !== null) ||
      typeof data.valuation_invalid !== 'boolean' ||
      (data.valuation_invalid && data.status !== 'REVIEW') ||
      !validConfig(data.config)) throw new Error('state')
  const {accounts,quotes,orders,fills,metrics,logs} = data
  if (!rows(accounts,a => a.currency) || accounts.length !== 2 ||
      !accounts.every(a => local(a) && natural(a.cash_minor) && natural(a.shares) &&
        natural(a.reserved_minor) && a.reserved_minor <= a.cash_minor &&
        natural(a.reserved_shares) && a.reserved_shares <= a.shares) ||
      !rows(quotes) || !quotes.every(q => route(q.route) &&
        utc(q.at) && (q.price_minor === null || positive(q.price_minor))) ||
      !rows(orders,o => o.order_id) || !orders.every(o => transaction(o) &&
        (o.side === 'BUY' || (o.side === 'SELL' && name(o.exit_id))) &&
        name(o.status) && (o.reason === null || typeof o.reason === 'string')) ||
      !rows(fills,f => f.execution_id) || !fills.every(f => transaction(f) &&
        (f.side === undefined || f.side === 'BUY' || f.side === 'SELL') &&
        name(f.execution_id) && natural(f.fee_minor)) ||
      !rows(metrics,m => JSON.stringify([m.strategy,m.currency])) ||
      !metrics.every(m => local(m) && name(m.strategy) && natural(m.fees_minor) &&
        integer(m.realized_minor) && natural(m.closed_trades) &&
        (m.closed_trades === 0 ? m.win_rate_bps === null : natural(m.win_rate_bps) && m.win_rate_bps <= 10000) &&
        [m.net_minor,m.return_bps,m.max_drawdown_bps].every(nullable)) ||
      !rows(logs) || !logs.every(l => name(l.code) && utc(l.at))) throw new Error('snapshot')
  const sales = orders.filter(o => o.side === 'SELL')
  if (new Set(sales.map(o => o.exit_id)).size !== sales.length) throw new Error('duplicate exit')
  for (const fill of fills) {
    const order = orders.find(o => o.order_id === fill.order_id)
    // The original nine-field BUY fill has no side. A sale must explicitly say SELL.
    if (order?.status !== 'FILLED' || order.side !== (fill.side ?? 'BUY') ||
        !['route','strategy','currency','qty','at','price_minor'].every(k => fill[k] === order[k]))
      throw new Error('unmatched fill')
  }
  if (sales.some(o => o.status === 'FILLED' &&
      (o.reason !== null || fills.filter(f => f.order_id === o.order_id).length !== 1)))
    throw new Error('unmatched sale')
  if (data.valuation_invalid && metrics.some(m => m.net_minor !== null ||
      m.return_bps !== null || m.max_drawdown_bps !== null)) throw new Error('valuation')
  return data
}

export function permitted(data,action) {
  if (!data?.allowed_actions.includes(action) || data.status === 'REVIEW') return false
  if (action === 'exit') return data.status === 'PAUSED' && name(data.exit_id) &&
    data.quotes.at(-1)?.route === data.config.route && positive(data.quotes.at(-1).price_minor) &&
    data.orders.every(o => ['REJECTED','FILLED'].includes(o.status) && o.exit_id !== data.exit_id) &&
    data.accounts.every(a => !a.reserved_shares && !a.reserved_minor)
  if (action === 'stop') return data.status !== 'STOPPED'
  if (action === 'pause') return data.status === 'RUNNING'
  return data.status === 'PAUSED' && ['start','configure'].includes(action)
}

// No HTTP success alone confirms an action. A missing reply never triggers a retry.
export function confirmed(data,command) {
  switch (command.action) {
    case 'stop': return stopReason(data) === 'STOP' && data.allowed_actions.length === 0
    case 'start': return data.status === 'RUNNING' || data.status === 'COMPLETE'
    case 'pause': return data.status === 'PAUSED'
    case 'configure': return data.status === 'PAUSED' &&
      Object.entries(command.config).every(([key,value]) => data.config[key] === value)
    default: return false
  }
}
