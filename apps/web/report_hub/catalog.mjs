import {readContracts} from '../option_replay/history.mjs'
import {selectCost} from '../overnight/view.jsx'

export const products = {
  backtest:'Single-day stocks',
  overnight:'Overnight stocks',
  option_replay:'Option replay',
  half_day:'Half-day stocks',
  split:'Stock split',
}
export const markets = {US:'USD', HK:'HKD'}

function readSlot(id) {
  const nodes = document.querySelectorAll('script[type="application/json"]#'+id)
  return nodes.length === 1 ? nodes[0].textContent : undefined
}

function exactKeys(value,keys) {
  return value !== null && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === keys.length && keys.every(key => Object.hasOwn(value,key))
}

// Both grids use overnight-v1. Validate the entire slot against the pinned
// profile before exposing any market, including the currently inactive mode.
function validOvernight(report) {
  const modes = ['full','gap']
  const books = ['strategy','hold']
  const tiers = ['0','1','2']
  if (selectCost && report.strategy !== 'trend-2-v1') return false
  if (!exactKeys(report.markets,Object.keys(markets).map(id => id+'-S'))) return false
  for (const [id,currency] of Object.entries(markets)) {
    const route = id+'-S'
    const stock = report.markets[route]
    if (stock?.currency !== currency || !exactKeys(stock.scenarios,modes)) return false
    for (const mode of modes) {
      const grid = stock.scenarios[mode]
      if (!selectCost) {
        if (!exactKeys(grid,books) || !grid.strategy || !grid.hold) return false
        continue
      }
      if (!exactKeys(grid,tiers)) return false
      for (const tier of tiers) {
        if (!exactKeys(grid[tier],books) || !selectCost(report,route,currency,mode,Number(tier))) return false
      }
    }
  }
  return true
}

export function casesFor(product,route) {
  if (product === 'split') return {confirmed:'Notice on time',late:'Notice late by 1 ms',missing:'No notice'}
  const cases = {before:'Before close (−1 ms)',at:'At close',after:'After close (+1 ms)',
    'new-at':'New quote at close','new-after':'New quote after close','no-slot':'No closing quote'}
  if (route === 'HK-S') cases.afternoon = 'Afternoon quote'
  return cases
}

const utc = value => typeof value === 'string' && /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/.test(value)
const amount = value => typeof value === 'string' && /^-?\d+\.\d\d$/.test(value)
const optional = value => value === 'NA' || amount(value)

function validHalfDay(p,mode,i) {
  // #43 schedules the close probe at index 2. In no-slot this is the later open.
  const closed = i === 2 && mode !== 'before' && mode !== 'no-slot'
  return closed ? p.reason === 'SESSION_CLOSED' && p.equity === 'NA'
    : p.reason === null && amount(p.equity)
}

function validSplit(p,ref,route,mode,i) {
  // The pinned tape goes ex-split at point five. A late notice first
  // applies at point six and never restores the opening valuation.
  const unconfirmed = (mode === 'missing' && i >= 4) || (mode === 'late' && i === 4)
  if (p.reason !== (unconfirmed ? 'SPLIT_UNCONFIRMED' : null) ||
      (p.equity === 'NA') !== unconfirmed) return false
  return optional(p.raw) && optional(p.unitCost) && Array.isArray(p.research) &&
    p.research.length <= 2 && p.research.every(amount) &&
    (p.notice === null || p.notice === route+'-split-1') && p.notice === ref.notice &&
    typeof p.adjusted === 'boolean' && p.adjusted === ref.adjusted && (!p.adjusted || p.notice !== null)
}

function validSession(report,product) {
  const split = product === 'split'
  if (report.source !== product || !exactKeys(report.markets,['US-S','HK-S'])) return false
  for (const [market,currency] of Object.entries(markets)) {
    const route = market+'-S'
    const stock = report.markets[route]
    const modes = Object.keys(casesFor(product,route))
    if (stock?.currency !== currency || !exactKeys(stock.scenarios,modes) ||
        (!split && !utc(stock.close))) return false
    for (const mode of modes) {
      const pair = stock.scenarios[mode]
      if (!exactKeys(pair,['strategy','hold'])) return false
      const ids = split ? '12345689' : mode === 'no-slot' ? '125' : '1235'
      for (const [name,book] of Object.entries(pair)) {
        if (book.route !== route || book.scenario !== mode || book.book !== name ||
            !optional(book.net) || !Number.isInteger(book.fills) ||
            !Array.isArray(book.points) || book.points.length !== ids.length) return false
        for (const [i,p] of book.points.entries()) {
          const ref = pair.strategy.points[i]
          if (p.id !== market[0]+ids[i] || !utc(p.source) || !utc(p.at) ||
              p.at !== ref.at || p.source !== ref.source || !amount(p.cash) || !amount(p.fees) ||
              !optional(p.equity) || !Number.isInteger(p.shares) ||
              !(p.target === null || Number.isInteger(p.target)) ||
              !(p.fill === null || typeof p.fill === 'string' && /^[+-]\d+@\d+\.\d\d$/.test(p.fill)) ||
              p.reason !== ref.reason ||
              (split ? !validSplit(p,ref,route,mode,i) : !validHalfDay(p,mode,i))) return false
        }
      }
    }
  }
  return true
}

export async function openReport(market, product) {
  const missing = {state:'missing'}
  try {
    const manifest = readSlot('plan')
    const plan = JSON.parse(manifest)
    const slots = document.querySelectorAll('script#'+product)
    if (plan[product] === null && slots.length === 0) return {state:'skipped'}
    const raw = readSlot(product)
    if (!raw || slots.length !== 1) return missing
    const hash = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(raw))
    const actual = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2,'0')).join('')
    const current = () => raw === readSlot(product) && manifest === readSlot('plan') &&
      document.querySelectorAll('script#'+product).length === 1
    if (actual !== plan[product] || !current()) return missing
    if (product === 'option_replay') {
      // Validate the complete upstream four-contract history before filtering.
      const contracts = readContracts(raw)?.filter(c => c.market === market)
      return contracts?.length === 2 ? {state:'ready', contracts, current} : missing
    }
    const report = JSON.parse(raw)
    if (product === 'half_day' || product === 'split') {
      return validSession(report,product) ? {state:'ready', report, current} : missing
    }
    if (report.source !== (product === 'backtest' ? 'micro-129-v1' : 'overnight-v1')) return missing
    const stock = report.markets[market+'-S']
    if (stock?.currency !== markets[market]) return missing
    if (product === 'overnight') {
      return validOvernight(report) ? {state:'ready', report, current} : missing
    }
    for (const mode of ['original','corrected','at-cutoff','late']) {
      const pair = stock.scenarios[mode]
      if (!pair?.strategy || !pair.hold) return missing
    }
    return {state:'ready', report, current}
  } catch {
    return missing
  }
}
