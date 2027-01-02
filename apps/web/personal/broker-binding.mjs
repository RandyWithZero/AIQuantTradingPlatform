import {sources} from './broker-reports.mjs'

const scope = ['synthetic','connected','trading_enabled','live_enabled','allow_options','saved','sources','state']
const fields = {
  UNBOUND:[],
  CHOOSING:['source','flow_id','choices'],
  CONFIRMING:['source','flow_id','option_id','label'],
  SIMULATED:['source','binding_id','option_id','label'],
}
const identifier = value => typeof value === 'string' && /^[a-f0-9]{32}$/.test(value)

// Validate the fixed synthetic namespace, including the masked label. Only the
// returned choices become buttons. Never take an account or flow ID from the DOM.
function option(source,row) {
  if (!row || typeof row.option_id !== 'string') return false
  const match = /^(IBKR|TIGER)-DEMO-([12])$/.exec(row.option_id)
  return !!match && match[1] === source && row.label === '•••• '+(source === 'IBKR' ? '010' : '020')+match[2]
}

export function validBinding(view) {
  if (view?.synthetic !== true || view.connected !== false || view.trading_enabled !== false ||
      view.live_enabled !== false || view.allow_options !== false ||
      typeof view.state !== 'string' || !Object.hasOwn(fields,view.state) ||
      view.saved !== (view.state === 'SIMULATED') || !Array.isArray(view.sources) ||
      view.sources.length !== sources.length || !sources.every(s => view.sources.includes(s))) return false
  const keys = [...scope,...fields[view.state]]
  if (Object.keys(view).length !== keys.length || !keys.every(k => Object.hasOwn(view,k))) return false
  if (view.state === 'UNBOUND') return true
  if (!sources.includes(view.source)) return false
  if (view.state === 'SIMULATED') return identifier(view.binding_id) && option(view.source,view)
  if (!identifier(view.flow_id)) return false
  if (view.state === 'CONFIRMING') return option(view.source,view)
  return Array.isArray(view.choices) && view.choices.length > 0 &&
    view.choices.every(row => option(view.source,row) && Object.keys(row).length === 2) &&
    new Set(view.choices.map(row => row.option_id)).size === view.choices.length
}

export function matchesBinding(view,command) {
  if (!validBinding(view)) return false
  if (!command) return true
  const {action,source,option_id,flow_id} = command
  if (action === 'cancel' || action === 'unlink') return view.state === 'UNBOUND'
  if (source !== view.source) return false
  if (action === 'authorize') return view.state === 'CHOOSING'
  if (option_id !== view.option_id) return false
  if (action === 'select') return view.state === 'CONFIRMING' && view.flow_id !== flow_id
  return action === 'confirm' && view.state === 'SIMULATED'
}

async function send(command,signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const options = {signal,mode:'same-origin',credentials:'omit',redirect:'error',cache:'no-store'}
  if (command) Object.assign(options,{
    method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(command),
  })
  const response = await fetch('/api/broker-binding',options)
  if (response.status === 409) return {error:'stale'}
  const data = await response.json()
  if (response.status === 503 && data?.error === 'BINDING_UNCONFIRMED') return {error:'storage'}
  if (response.status === 503 && data?.error === 'AUTHORIZATION_FAILED') return {error:'denied'}
  if (response.status !== 200 || !matchesBinding(data,command)) return {error:'unknown'}
  return {view:data}
}

export function bindingReader(paint,request = send) {
  let current
  function cancel() {
    current?.abort()
    current = null
  }
  async function read(command) {
    if (current) return
    const ticket = current = new AbortController()
    paint({pending:true})
    const timer = setTimeout(() => {
      if (current !== ticket) return
      cancel()
      paint({error:'unknown'})
    },5000)
    try {
      const result = await request(command,ticket.signal)
      if (current === ticket) paint(result)
    } catch {
      if (current === ticket) paint({error:'unknown'})
    } finally {
      clearTimeout(timer)
      if (current === ticket) current = null
    }
  }
  return {read,cancel}
}
