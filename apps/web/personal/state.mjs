// Relay personal demo. Only formatter conversions happen in the browser.
export const currency = {'US-S':'USD','HK-S':'HKD'}
export const MAX_CONFIG_INTEGER = 999_999_999

// All three forms accept at most nine significant decimal digits. Keep invalid
// edits as text so rounding or underflow cannot turn them into a saved integer.
export function integerInput(raw) {
  return /^0*[0-9]{1,9}$/.test(raw) ? Number(raw) : raw
}

export const actions = ['configure','start','pause','stop','exit']
const integer = Number.isSafeInteger
const natural = n => integer(n) && n >= 0
const positive = n => natural(n) && n > 0
const positiveSetting = n => positive(n) && n <= MAX_CONFIG_INTEGER
const name = value => typeof value === 'string' && value.trim().length > 0
export const utc = value => name(value) && Number.isFinite(Date.parse(value)) &&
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
  return formatHundredths(value)
}

// Keep exact fill products as BigInt through the decimal split.
function formatHundredths(value) {
  const digits = String(value < 0 ? -value : value).padStart(3,'0')
  return (value < 0 ? '−' : '')+digits.slice(0,-2)+'.'+digits.slice(-2)
}

export function metricRow(m,t,renderChange = text => text) {
  const unknown = t('unknown')
  const percent = value => value === null ? unknown : hundredths(value)+'%'
  // The ledger rounds basis points independently. A nonzero P&L can have a flat return.
  function change(value,suffix) {
    if (value === null) return renderChange(unknown,'unknown',null)
    const text = hundredths(value)+suffix
    if (value > 0) return renderChange(text,'gain',t('gain'))
    if (value < 0) return renderChange(text,'loss',t('loss'))
    return renderChange(text,'flat',t('flat'))
  }
  return [m.strategy,m.currency,change(m.net_minor,''),change(m.return_bps,'%'),hundredths(m.fees_minor),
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
      [t('cash'),hundredths(account.cash_minor)],
      [t('reserved'),hundredths(account.reserved_minor)],
      [t('remaining'),account.shares],
      [t('frozen'),account.reserved_shares],
      [t('historical'),last ? hundredths(last.price_minor) : '—'],
    ],
    asOf:last?.at,
    timeLabel:stopped ? t('lastValuation') : t('quoteAt'),
    warning:stopped ? t('openPosition') : null,
  }
}

// A log entry describes one recorded step. It cannot acknowledge a current control.
export function eventLabel(code,t) {
  switch (code) {
    case 'CONFIGURE': return t('configured')
    case 'START': return t('started')
    case 'PAUSE': return t('paused')
    case 'COMPLETE': return t('complete')
    case 'HOLD': return t('holdFrame')
    case 'STOP': return t('stopEvent')
    case 'STOP_LOSS': return t('stopLossEvent')
    case 'LIMIT_EXCEEDED': return t('rejected')+' · '+t('riskLimit')
    case 'NO_POSITION': return t('rejectedSale')+' · '+t('noPosition')
    case 'INSUFFICIENT_SHARES': return t('rejectedSale')+' · '+t('insufficientShares')
    case 'NO_NEXT_QUOTE': return t('rejectedSale')+' · '+t('noQuote')
    case 'QUOTE_STALE': return t('staleQuote')
    case 'STALE_QUOTE': return t('quoteSnapshotMismatch')
    case 'INVALID_QUOTE': return t('invalidQuote')
    case 'INVALID_SIGNAL': return t('invalidSignal')
    case 'MODEL_ERROR': return t('modelError')
    case 'READY': return t('buyReserved')
    case 'ATTEMPTED': return t('buyPending')
    case 'CONFIRMED': return t('buyBooking')
    case 'FILLED': return t('buyBooked')
    case 'EXIT_READY': return t('sellReserved')
    case 'EXIT_ATTEMPTED': return t('sellPending')
    case 'EXIT_CONFIRMED': return t('sellBooking')
    case 'EXIT_FILLED': return t('booked')
    case 'DUPLICATE': return t('duplicateFill')
    case 'PENDING_ORDER': return t('pendingOrder')
    case 'UNRESOLVED_ATTEMPT': return t('unresolvedOrder')
    case 'REVIEW': return t('review')
    case 'RECONCILED': return t('reconciled')
    default: return t('unknownEvent')
  }
}

export function stopReason(data) {
  if (data?.status !== 'STOPPED') return null
  return data.stop_reason
}

export function stoppedLabel(data,t) {
  switch (stopReason(data)) {
    case 'STOP_LOSS': return t('stopLossHalt')
    case 'STOP': return confirmed(data,{action:'stop'}) ?
      t('manualStop') :
      t('inconsistentStop')
    default: return t('unknownStop')
  }
}

const builtInModel = model => model === 'offline' || model === 'hold_only'

export function modelLabel(model,t) {
  if (model === 'offline') return t('offlineModel')
  if (model === 'hold_only') return t('holdOnlyModel')
  throw new Error('invalid model')
}

const validThreshold = value => natural(value) && value <= 10000
const validStopLoss = value => positive(value) && value <= 10000

// integerInput leaves digit-only overflow as text. A whole lot can still exceed the cap.
export function orderSizeError(value,market,t) {
  const hk = market === 'HK-S'
  if (positiveSetting(value) && (!hk || value % 100 === 0)) return null
  if ((market === 'US-S' && value === 0) || (typeof value === 'string' && /^[0-9]+$/.test(value)) ||
      (integer(value) && value > MAX_CONFIG_INTEGER))
    return hk ? t('hkShareRange').replace('{max}',MAX_CONFIG_INTEGER - MAX_CONFIG_INTEGER % 100) :
      t('shareRange').replace('{max}',MAX_CONFIG_INTEGER)
  return t('wholeShares')
}

// Display only. Never coerce an unfinished edit or change the submit checks.
export function integerFieldError(key,value,market,t,stopCap = null) {
  if (typeof value === 'string' && value !== '' && !/^[0-9]+$/.test(value)) return t('integerFormat')
  switch (key) {
    case 'qty':
      return orderSizeError(value,market,t)
    case 'max_shares':
      return positiveSetting(value) ? null : t('shareRange').replace('{max}',MAX_CONFIG_INTEGER)
    case 'max_order_minor':
      return positiveSetting(value) ? null :
        t('orderCapRange').replace('{max}',MAX_CONFIG_INTEGER).replace('{currency}',currency[market])
    case 'min_move_bps':
      return validThreshold(value) ? null : t('bpsRange').replace('{min}',0).replace('{max}',10000)
    case 'stop_loss_bps':
      return validStopLoss(value) && (stopCap === null || value <= stopCap) ? null :
        t('bpsRange').replace('{min}',1).replace('{max}',stopCap ?? 10000)
  }
}

export function validConfig(config) {
  return !!config && config.strategy === 'demo' && builtInModel(config.model) &&
    (!Object.hasOwn(config,'min_move_bps') || validThreshold(config.min_move_bps)) &&
    Object.keys(config).length === (Object.hasOwn(config,'min_move_bps') ? 8 : 7) &&
    route(config.route) && positiveSetting(config.qty) &&
    (config.route !== 'HK-S' || config.qty % 100 === 0) &&
    positiveSetting(config.max_shares) && positiveSetting(config.max_order_minor) &&
    validStopLoss(config.stop_loss_bps)
}

// Start and edits bind the exact saved fields. A missing legacy threshold differs from explicit zero.
export function sameConfig(saved,expected) {
  return validConfig(saved) && validConfig(expected) &&
    Object.keys(saved).length === Object.keys(expected).length &&
    Object.keys(saved).every(key => Object.hasOwn(expected,key) && expected[key] === saved[key])
}

// These limits follow the last accepted snapshot, even after a full exit.
export function configLimits(data) {
  return {
    lockedRoute:data.quotes.length ? data.config.route : null,
    stopCap:data.fills.length ? data.config.stop_loss_bps : null,
  }
}

// Format each visible input independently. Never materialize a legacy default in the payload.
export function configConversions(data,draft,t) {
  const form = draft?.config ?? data.config
  const {stopCap} = configLimits(data)
  const source = draft ? t('draftValue') : t('savedValue')
  const percent = value => source+' · '+hundredths(value)+'%'
  return {
    max_order_minor:route(form.route) && positiveSetting(form.max_order_minor) ?
      source+' · '+hundredths(form.max_order_minor)+' '+currency[form.route] : null,
    stop_loss_bps:validStopLoss(form.stop_loss_bps) && (stopCap === null || form.stop_loss_bps <= stopCap) ?
      percent(form.stop_loss_bps) : null,
    min_move_bps:!Object.hasOwn(form,'min_move_bps') ? t('legacyDefault')+' · '+hundredths(0)+'%' :
      validThreshold(form.min_move_bps) ? percent(form.min_move_bps) : null,
  }
}

export function canApplyConfig(data,config) {
  if (!validConfig(config)) return false
  const {lockedRoute,stopCap} = configLimits(data)
  return (!lockedRoute || config.route === lockedRoute) &&
    (stopCap === null || config.stop_loss_bps <= stopCap)
}

function matchesFillTime(order,fill,opening) {
  // SELL uses its execution quote. Legacy buys without a decision clock were synchronous.
  if (order.side === 'SELL' || !Object.hasOwn(order,'decision_at')) return fill.at === order.at
  if (fill.at !== order.decision_at || opening?.route !== order.route || opening.at !== order.at)
    return false
  // Independently reject impossible FILLED snapshots at the opening quote's expiry.
  const age = Date.parse(order.decision_at) - Date.parse(order.at)
  return age >= 0 && age < 5000
}

// A personal store has one opening. Until it books there are no shares to sell.
function validUnbookedBuy(data,order) {
  if (order !== data.orders[0] || data.fills.length || data.accounts.some(a => a.shares !== 0))
    return false
  if (order.status === 'REJECTED') {
    return data.accounts.every(a => a.reserved_minor === 0) &&
      data.orders.slice(1).every(o => o.side === 'SELL' && o.route === order.route &&
        o.strategy === order.strategy && o.status === 'REJECTED' && o.reason === 'NO_POSITION')
  }
  if (!['READY','ATTEMPTED','CONFIRMED'].includes(order.status) || data.orders.length !== 1)
    return false
  // The outstanding approval reserves the gross order amount, excluding fees.
  const amount = BigInt(order.qty) * BigInt(order.price_minor)
  return data.accounts.every(a => BigInt(a.reserved_minor) === (a.currency === order.currency ? amount : 0n))
}

function validFirstFrame(data) {
  const buys = data.orders.filter(order => order.side === 'BUY')
  if (buys.some(order => order.status !== 'FILLED' && !validUnbookedBuy(data,order))) return false
  // Legacy stores lack model evidence. Check the orders above but never infer the signal.
  if (!Object.hasOwn(data,'first_frame') || data.first_frame === null) return true
  const frame = data.first_frame
  if (!frame || typeof frame !== 'object' || Array.isArray(frame) || Object.keys(frame).length !== 8 ||
      !stock(frame) || frame.route !== data.config.route || !builtInModel(frame.model) ||
      !utc(frame.at) || !natural(frame.min_move_bps) || frame.min_move_bps > 10000 ||
      !positive(frame.price_minor) || !positive(frame.reference_minor)) return false
  const tick = frame.route === 'HK-S' ? 5 : 1
  if (frame.price_minor % tick !== 0 || frame.reference_minor % tick !== 0) return false

  const matches = row => row && row.route === frame.route && row.at === frame.at &&
    row.price_minor === frame.price_minor
  const first = data.quotes[0]
  if (frame.action === 'HOLD') return matches(first) && !buys.length && !data.fills.length
  const [order] = buys
  if (frame.model === 'hold_only' || frame.action !== 'BUY' || buys.length !== 1 || order !== data.orders[0] ||
      order.strategy !== data.config.strategy || !matches(order)) return false
  // Pending orders can precede the first mark. FILLED is also checked
  // against the unique booked execution in readState.
  if (order.status === 'REJECTED') return matches(first) && name(order.reason)
  if (order.reason !== null) return false
  if (order.status === 'FILLED') return matches(first)
  return !first || matches(first)
}

const bookKey = row => JSON.stringify([row.strategy,row.currency])

export function feesMatch({fees_minor,fills}) {
  return fees_minor !== undefined &&
    fills.reduce((sum,f) => sum + BigInt(f.fee_minor),0n) === BigInt(fees_minor)
}

const shareChange = fill => fill.side === 'SELL' ? -BigInt(fill.qty) : BigInt(fill.qty)
export const cashChange = fill => -shareChange(fill) * BigInt(fill.price_minor) - BigInt(fill.fee_minor)

function fillCashText(fill,t) {
  const change = cashChange(fill)
  const direction = change < 0n ? t('outflow') : change > 0n ? t('inflow') : t('noCashChange')
  return direction+' '+(change > 0n ? '+' : '')+formatHundredths(change)+' '+fill.currency
}

export function fillRows({fills},t,stamp = at => at) {
  return fills.map(f => [f.execution_id,f.order_id,f.strategy,f.route,f.currency,
    f.side === 'SELL' ? t('sell') : t('buy'),f.qty,hundredths(f.price_minor),hundredths(f.fee_minor),
    fillCashText(f,t),stamp(f.at)])
}

// Match the ledger's exact Fraction rounding to the nearest even basis point on ties.
function winRateBps(wins,closed) {
  if (!closed) return null
  const scaled = wins * 10000n
  const whole = scaled / closed
  const twiceRemainder = 2n * (scaled % closed)
  const up = twiceRemainder > closed || (twiceRemainder === closed && whole % 2n === 1n)
  return Number(up ? whole + 1n : whole)
}

function checkClosedMetrics(data,{fills,realized_minor,net_minor,closed_trades,win_rate_bps}) {
  if (!fills.length) return
  // Preserve journal order within each strategy and currency, including same-time fills.
  let shares = 0n, flow = 0n, lastClose = 0n, closed = 0n, wins = 0n
  for (const fill of fills) {
    shares += shareChange(fill)
    if (shares < 0n) throw new LedgerMismatch(data,'trades')
    flow += cashChange(fill)
    if (shares === 0n) {
      closed++
      if (flow > lastClose) wins++
      lastClose = flow
    }
  }
  // An open round still has entry costs but cannot change previous results.
  if (shares === 0n && (BigInt(realized_minor) !== flow || (net_minor !== null && BigInt(net_minor) !== flow)))
    throw new LedgerMismatch(data,'pnl')
  if (BigInt(closed_trades) !== closed || win_rate_bps !== winRateBps(wins,closed))
    throw new LedgerMismatch(data,'trades')
}

// Per-currency opening balances in backend/core/personal.py. Reservations
// remain part of total cash. Only paired fills move cash, across all strategies.
export function cashMatches({accounts,fills}) {
  const cash = {USD:1_000_000n,HKD:1_000_000n}
  for (const fill of fills) cash[fill.currency] += cashChange(fill)
  return accounts.every(a => BigInt(a.cash_minor) === cash[a.currency])
}

export class LedgerMismatch extends Error {
  constructor(data,field) {
    super('unmatched '+field)
    this.field = field
    // Only after scope and structural validation. Never retain the faulty ledger.
    this.canStop = permitted(data,'stop')
  }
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
      !rows(metrics,bookKey) ||
      !metrics.every(m => local(m) && name(m.strategy) && natural(m.fees_minor) &&
        integer(m.realized_minor) && natural(m.closed_trades) &&
        (m.closed_trades === 0 ? m.win_rate_bps === null : natural(m.win_rate_bps) && m.win_rate_bps <= 10000) &&
        [m.net_minor,m.return_bps,m.max_drawdown_bps].every(nullable)) ||
      !rows(logs) || !logs.every(l => name(l.code) && utc(l.at))) throw new Error('snapshot')
  const sales = orders.filter(o => o.side === 'SELL')
  if (new Set(sales.map(o => o.exit_id)).size !== sales.length) throw new Error('duplicate exit')
  // Even NO_POSITION is recorded only after the request passes the size and lot checks.
  if (sales.some(o => o.status === 'REJECTED' &&
      (o.qty > MAX_CONFIG_INTEGER || (o.route === 'HK-S' && o.qty % 100 !== 0))))
    throw new Error('invalid rejected sale quantity')
  if (sales.some(o => o.status === 'FILLED' && o.reason !== null)) throw new Error('unmatched sale')
  // Each FILLED order in the personal simulator has exactly one full execution.
  const unmatched = new Map(orders.filter(o => o.status === 'FILLED').map(o => [o.order_id,o]))
  // The simulator starts flat. Reserved shares remain in the total until sold.
  const netShares = {USD:0n,HKD:0n}
  for (const fill of fills) {
    const order = unmatched.get(fill.order_id)
    // The original nine-field BUY fill has no side. A sale must explicitly say SELL.
    if (!order || order.side !== (fill.side ?? 'BUY') || !matchesFillTime(order,fill,quotes[0]) ||
        !['route','strategy','currency','qty','price_minor'].every(k => fill[k] === order[k]))
      throw new Error('unmatched fill')
    netShares[order.currency] += shareChange(fill)
    unmatched.delete(fill.order_id)
  }
  if (unmatched.size) throw new Error('unmatched order')
  if (!validFirstFrame(data)) throw new Error('first frame')
  if (accounts.some(a => BigInt(a.shares) !== netShares[a.currency])) throw new Error('unmatched shares')
  if (data.valuation_invalid && metrics.some(m => m.net_minor !== null ||
      m.return_bps !== null || m.max_drawdown_bps !== null)) throw new Error('valuation')
  const books = new Map(metrics.map(m => [bookKey(m),{...m,fills:[]}]))
  for (const fill of fills) {
    const book = books.get(bookKey(fill))
    if (!book) throw new LedgerMismatch(data,'fees')
    book.fills.push(fill)
  }
  for (const book of books.values()) if (!feesMatch(book)) throw new LedgerMismatch(data,'fees')
  if (!cashMatches(data)) throw new LedgerMismatch(data,'cash')
  for (const book of books.values()) checkClosedMetrics(data,book)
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
    case 'start': return (data.status === 'RUNNING' || data.status === 'COMPLETE') &&
      sameConfig(data.config,command.config)
    case 'pause': return data.status === 'PAUSED'
    case 'configure': {
      if (data.status !== 'PAUSED' || !validConfig(command.base_config) || !validConfig(command.config)) return false
      // A legacy seven-field edit may acquire the server's default threshold on save.
      return sameConfig(data.config,command.config) ||
        (!Object.hasOwn(command.config,'min_move_bps') && sameConfig(data.config,{...command.config,min_move_bps:0}))
    }
    default: return false
  }
}
