import {cashMatches,currency,feesMatch,permitted} from './state.mjs'

function account(data) {
  return data.accounts.find(a => a.currency === currency[data.config.route])
}

export function sharesHeld(data) {
  return account(data).shares
}

function inBook(data,row) {
  return row.strategy === data.config.strategy && row.currency === currency[data.config.route]
}

function fees(data) {
  return data.metrics.find(m => inBook(data,m))?.fees_minor
}

// Retain the original flat execution records, independent of subsequent snapshots.
export function exitBasis(data) {
  const {route,strategy} = data.config
  const {shares,cash_minor,reserved_shares,reserved_minor} = account(data)
  const fills = data.fills.filter(f => inBook(data,f)).map(f => ({...f}))
  return {route,strategy,shares,cash_minor,reserved_shares,reserved_minor,fees_minor:fees(data),fills}
}

export function exitProblem(data,qty) {
  if (!permitted(data,'exit')) return 'UNAVAILABLE'
  const shares = sharesHeld(data)
  if (!shares) return 'NO_POSITION'
  if (!Number.isSafeInteger(qty) || qty <= 0 || qty > 999999999 || (data.config.route === 'HK-S' && qty % 100))
    return 'QUANTITY_INVALID'
  if (qty > shares) return 'INSUFFICIENT_SHARES'
  const fees_minor = fees(data)
  if (fees_minor === undefined) return 'MISSING_FEES'
  if (!feesMatch({fees_minor,fills:data.fills.filter(f => inBook(data,f))})) return 'FEE_MISMATCH'
  return cashMatches(data) ? null : 'CASH_MISMATCH'
}

export function exitWarning(exitPending,outcome,t) {
  if (!exitPending || outcome === 'pending') return null
  return t('saleUnverified')
}

export function exitNotice({data,action,outcome,exitPending,exitUsed,exitCheck},t) {
  if (!exitCheck) {
    if (!exitPending && exitUsed && permitted(data,'exit') && sharesHeld(data) > 0) return t('saleAlreadySubmitted')
    return exitPending && action === 'exit' && outcome === 'unknown' ? t('saleReceiptMissing') : null
  }
  const {exit_id,reason} = exitCheck
  const prefix = [t('saleReceiptMissing'),t('checkedExit')+' '+exit_id]
  switch (exitCheck.outcome) {
    case 'filled': return [...prefix,t('booked')].join(' · ')
    case 'rejected': return [...prefix,t('rejectedSale'),reasonLabel(reason,t)].join(' · ')
    case 'halted': return [...prefix,t('stopLossHalt')].join(' · ')
    default: return null
  }
}

export function reasonLabel(code,t) {
  switch (code) {
    case 'MISSING_FEES': return t('feesUnknown')
    case 'FEE_MISMATCH': return t('feeMismatch')
    case 'CASH_MISMATCH': return t('cashMismatch')
    case 'UNAVAILABLE': return t('pauseToSell')
    case 'QUANTITY_INVALID': return t('wholeShares')
    case 'NO_POSITION': return t('noPosition')
    case 'INSUFFICIENT_SHARES': return t('insufficientShares')
    case 'LIMIT_EXCEEDED': return t('riskLimit')
    case 'QUOTE_STALE': return t('staleQuote')
    case 'STALE_QUOTE': return t('quoteSnapshotMismatch')
    case 'NO_NEXT_QUOTE': return t('noQuote')
    default: return t('unknownReason')
  }
}

export function orderLabel(status,t) {
  switch (status) {
    case 'FILLED': return t('filled')
    case 'REJECTED': return t('rejected')
    case 'READY': return t('reservedOrder')
    case 'ATTEMPTED': return t('awaitingConfirmation')
    case 'CONFIRMED': return t('awaitingBooking')
    default: return t('unknown')
  }
}

// readState checks execution IDs for uniqueness and binds a filled SELL to exactly one fill.
// Both the command response and a later GET must reconcile to the same pre-sale book.
function reconcile(data,before,sale = null) {
  const after = exitBasis(data)
  const remaining = new Map(after.fills.map(f => [f.execution_id,f]))
  for (const prior of before.fills) {
    const current = remaining.get(prior.execution_id)
    const keys = Object.keys(prior)
    if (!current || Object.keys(current).length !== keys.length ||
        !keys.every(k => Object.hasOwn(current,k) && current[k] === prior[k]))
      throw new Error('changed execution')
    remaining.delete(prior.execution_id)
  }
  if (remaining.size !== (sale ? 1 : 0)) throw new Error('unexpected execution count')
  const [fill] = remaining.values()
  if (sale && (fill.side !== 'SELL' || fill.order_id !== sale.order_id))
    throw new Error('unexpected execution')
  const fee = fill ? BigInt(fill.fee_minor) : 0n
  const proceeds = fill ? BigInt(fill.qty) * BigInt(fill.price_minor) - fee : 0n
  if (!feesMatch(before) || !feesMatch(after) ||
      after.shares !== before.shares - (fill?.qty ?? 0) ||
      after.reserved_shares !== before.reserved_shares || after.reserved_minor !== before.reserved_minor ||
      BigInt(after.cash_minor) !== BigInt(before.cash_minor) + proceeds ||
      BigInt(after.fees_minor) !== BigInt(before.fees_minor) + fee)
    throw new Error('unreconciled sale')
}

// A status alone cannot identify the requested sale. Match its order and booking.
export function exitResult(data,attempt) {
  const {exit_id,route,strategy,qty} = attempt
  if (data.config.route !== route || data.config.strategy !== strategy) return null
  const matches = data.orders.filter(o => o.exit_id === exit_id)
  if (!matches.length && data.status === 'STOPPED' && data.stop_reason === 'STOP_LOSS' &&
      !data.allowed_actions.length) {
    reconcile(data,attempt)
    return {outcome:'halted'}
  }
  const [order] = matches
  if (matches.length !== 1 || order.route !== route ||
      order.side !== 'SELL' || order.qty !== qty || order.strategy !== strategy)
    return null
  if (order.status === 'REJECTED') {
    reconcile(data,attempt)
    if (!order.reason) throw new Error('missing rejection reason')
    return {outcome:'rejected',reason:order.reason}
  }
  if (order.status !== 'FILLED') return null
  reconcile(data,attempt,order)
  return {outcome:'filled'}
}
