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

const path = '/api/broker-binding'
const hex = bytes => Array.from(bytes,b => b.toString(16).padStart(2,'0')).join('')

async function send(command,signal,active) {
  if (location.origin !== 'http://127.0.0.1:8765' || !crypto.subtle) throw new Error('scope')
  const nonce = hex(crypto.getRandomValues(new Uint8Array(16)))
  const method = command ? 'POST' : 'GET'
  const headers = {'X-Binding-Request':nonce}
  const encoder = new TextEncoder()
  const raw = encoder.encode(command ? JSON.stringify(command) : '')
  if (command) headers['Content-Type'] = 'application/json'
  const response = await fetch(path,{
    method,headers,body:command ? raw : undefined,signal,
    mode:'same-origin',credentials:'omit',redirect:'error',cache:'no-store',
  })
  if (!active()) return
  if (response.status !== 200) {
    if (response.status === 409) return {error:'stale'}
    if (response.status === 503) {
      const data = await response.json()
      if (data?.error === 'BINDING_UNCONFIRMED') return {error:'storage'}
      if (data?.error === 'AUTHORIZATION_FAILED') return {error:'denied'}
    }
    return {error:'unknown'}
  }

  // ADR 0007 binds the exact wire bytes, including an empty GET body. Duplicate
  // headers are comma-joined by Fetch and cannot match a single digest.
  const proof = response.headers.get('X-Binding-Proof')
  if (!/^[0-9a-f]{64}$/.test(proof)) return {error:'unknown'}
  const bytes = new Uint8Array(await response.arrayBuffer())
  if (!active()) return
  const prefix = encoder.encode(['binding-v1',nonce,method,path,''].join('\0'))
  const input = new Uint8Array(prefix.length + raw.length + 1 + bytes.length)
  input.set(prefix)
  input.set(raw,prefix.length)
  input.set(bytes,prefix.length + raw.length + 1)
  const digest = await crypto.subtle.digest('SHA-256',input)
  if (!active()) return
  if (hex(new Uint8Array(digest)) !== proof) return {error:'unknown'}
  const data = JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes))
  return matchesBinding(data,command) ? {view:data} : {error:'unknown'}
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
    const active = () => current === ticket && !ticket.signal.aborted
    paint({pending:true})
    const timer = setTimeout(() => {
      if (!active()) return
      cancel()
      paint({error:'unknown'})
    },5000)
    try {
      const result = await request(command,ticket.signal,active)
      if (active()) paint(result)
    } catch {
      if (active()) paint({error:'unknown'})
    } finally {
      clearTimeout(timer)
      if (current === ticket) current = null
    }
  }
  return {read,cancel}
}
