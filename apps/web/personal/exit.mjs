import {currency,permitted} from './state.mjs'

function account(data) {
  return data.accounts.find(a => a.currency === currency[data.config.route])
}

export function sharesHeld(data) {
  return account(data).shares
}

// Copy primitives before sending. A later poll must not move the baseline.
export function exitBasis(data) {
  const {route,strategy} = data.config
  const {shares,cash_minor} = account(data)
  const metric = data.metrics.find(m => m.strategy === strategy && m.currency === currency[route])
  return {route,strategy,shares,cash_minor,fees_minor:metric?.fees_minor}
}

export function exitProblem(data,qty) {
  if (!permitted(data,'exit')) return 'UNAVAILABLE'
  const shares = sharesHeld(data)
  if (!shares) return 'NO_POSITION'
  if (!Number.isSafeInteger(qty) || qty <= 0 || qty > 999999999 || (data.config.route === 'HK-S' && qty % 100))
    return 'QUANTITY_INVALID'
  if (qty > shares) return 'INSUFFICIENT_SHARES'
  return exitBasis(data).fees_minor === undefined ? 'MISSING_FEES' : null
}

export function exitWarning(exitPending,outcome,t) {
  if (!exitPending || outcome === 'pending') return null
  return t('Sale unverified. Check orders and fills. Do not resubmit.',
    '卖出未核实，请核对订单与成交，勿重发。')
}

export function reasonLabel(code,t) {
  switch (code) {
    case 'MISSING_FEES': return t('Cumulative fees unavailable','缺少累计费用')
    case 'UNAVAILABLE': return t('Pause with a valid quote and no pending orders to sell.',
      '须先暂停，有有效报价且无未决订单时方可减仓。')
    case 'QUANTITY_INVALID': return t('Use whole shares, in lots of 100 for Hong Kong.',
      '请输入正整数股，港股须为 100 股的整数倍。')
    case 'NO_POSITION': return t('No shares held','当前无持仓')
    case 'INSUFFICIENT_SHARES': return t('Quantity exceeds position','卖出股数超过持仓')
    case 'LIMIT_EXCEEDED': return t('Risk limit exceeded','超过风控限额')
    case 'NO_NEXT_QUOTE': return t('No next quote','没有下一帧报价')
    default: return t('Unrecognized reason','未识别的原因')
  }
}

export function orderLabel(status,t) {
  switch (status) {
    case 'FILLED': return t('Filled','已成交')
    case 'REJECTED': return t('Rejected','已拒绝')
    case 'READY': return t('Reserved','已预留')
    case 'ATTEMPTED': return t('Awaiting confirmation','待确认')
    case 'CONFIRMED': return t('Awaiting booking','待入账')
    default: return t('Unknown','未知')
  }
}

// A status alone cannot identify the requested sale. Match its order and booking.
export function exitResult(data,attempt) {
  const {exit_id,route,strategy,qty,shares} = attempt
  const matches = data.orders.filter(o => o.exit_id === exit_id)
  if (!matches.length && data.status === 'STOPPED' && data.stop_reason === 'STOP_LOSS' &&
      !data.allowed_actions.length && data.config.route === route && sharesHeld(data) === shares)
    return {outcome:'halted'}
  const [order] = matches
  if (matches.length !== 1 || data.config.route !== route || order.route !== route ||
      order.side !== 'SELL' || order.qty !== qty || order.strategy !== strategy || data.config.strategy !== strategy)
    return null
  if (order.status === 'REJECTED' && order.reason && sharesHeld(data) === shares)
    return {outcome:'rejected',reason:order.reason}
  if (order.status !== 'FILLED') return null
  // readState verified one matching SELL fill. Never paint a contradictory ledger.
  const fill = data.fills.find(f => f.order_id === order.order_id)
  const after = exitBasis(data)
  const fee = BigInt(fill.fee_minor)
  const proceeds = BigInt(fill.qty) * BigInt(fill.price_minor) - fee
  if (after.shares !== shares - qty || after.fees_minor === undefined ||
      BigInt(after.cash_minor) !== BigInt(attempt.cash_minor) + proceeds ||
      BigInt(after.fees_minor) !== BigInt(attempt.fees_minor) + fee)
    throw new Error('unreconciled sale')
  return {outcome:'filled'}
}
