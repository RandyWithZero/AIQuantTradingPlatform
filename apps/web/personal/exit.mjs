import {currency,permitted} from './state.mjs'

export function sharesHeld(data) {
  return data.accounts.find(a => a.currency === currency[data.config.route]).shares
}

export function exitProblem(data,qty) {
  if (!permitted(data,'exit')) return 'UNAVAILABLE'
  const shares = sharesHeld(data)
  if (!shares) return 'NO_POSITION'
  if (!Number.isSafeInteger(qty) || qty <= 0 || qty > 999999999 || (data.config.route === 'HK-S' && qty % 100))
    return 'QUANTITY_INVALID'
  return qty > shares ? 'INSUFFICIENT_SHARES' : null
}

export function reasonLabel(code,t) {
  switch (code) {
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
  const {exit_id,route,qty,shares} = attempt
  const matches = data.orders.filter(o => o.exit_id === exit_id)
  if (!matches.length && data.status === 'STOPPED' && data.stop_reason === 'STOP_LOSS' &&
      !data.allowed_actions.length && data.config.route === route && sharesHeld(data) === shares)
    return {outcome:'halted'}
  const [order] = matches
  if (matches.length !== 1 || data.config.route !== route || order.route !== route ||
      order.side !== 'SELL' || order.qty !== qty || order.strategy !== data.config.strategy)
    return null
  if (order.status === 'REJECTED' && order.reason && sharesHeld(data) === shares)
    return {outcome:'rejected',reason:order.reason}
  // readState already verified the unique matching fill for this FILLED sale.
  if (order.status !== 'FILLED' || sharesHeld(data) !== shares - qty) return null
  return {outcome:'filled'}
}
