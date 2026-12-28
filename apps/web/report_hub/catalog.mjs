import {readContracts} from '../option_replay/history.mjs'
import {selectCost} from '../overnight/view.jsx'

export const products = {
  backtest:'Single-day stocks',
  overnight:'Overnight stocks',
  option_replay:'Option replay',
}
export const markets = {US:'USD', HK:'HKD'}

function readSlot(id) {
  const nodes = document.querySelectorAll('script[type="application/json"]#'+id)
  return nodes.length === 1 ? nodes[0].textContent : undefined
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
    if (report.source !== (product === 'backtest' ? 'micro-129-v1' : 'overnight-v1')) return missing
    const stock = report.markets[market+'-S']
    if (stock?.currency !== markets[market]) return missing
    if (product === 'overnight' && selectCost) {
      // Both revisions use overnight-v1. Only the pinned selector can accept
      // the cost grid. Never infer the profile from the incoming data.
      if (report.strategy !== 'trend-2-v1') return missing
      for (const mode of ['full','gap']) {
        for (const cost of [0,1,2]) {
          if (!selectCost(report,market+'-S',stock.currency,mode,cost)) return missing
        }
      }
      return {state:'ready', report, current}
    }
    const modes = product === 'backtest' ? ['original','corrected','at-cutoff','late'] : ['full','gap']
    for (const mode of modes) {
      const pair = stock.scenarios[mode]
      if (!pair?.strategy || !pair.hold) return missing
    }
    return {state:'ready', report, current}
  } catch {
    return missing
  }
}
