import {confirmed,permitted,readState,stopReason,validConfig} from './state.mjs'

export async function request(command,signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const response = await fetch(command ? '/api/control' : '/api/state',{
    signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
    ...(command ? {method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(command)} : {}),
  })
  if (response.status !== 200) throw new Error([400,403,409,422].includes(response.status) ? 'denied' : 'unknown')
  return response.json()
}

// At most one current read. A newer action supersedes a poll; no action is retried.
export function controller(send,paint) {
  let data = null
  let ticket = null
  let action = null
  let outcome = null
  let visible = true
  const render = () => paint({data,action,outcome,busy:!!ticket})
  async function update(command) {
    if (!visible) return
    if (command) {
      if (!permitted(data,command.action) || (command.action === 'configure' && !validConfig(command.config))) return
      if (ticket && action && outcome === 'pending' &&
          (command.action !== 'stop' || action === 'stop')) return
      action = command.action
      outcome = 'pending'
    } else if (ticket) return

    ticket?.abort()
    const current = new AbortController()
    ticket = current
    const timeout = setTimeout(() => current.abort(),5000)
    render()
    try {
      const raw = await send(command,current.signal)
      if (ticket !== current) return
      current.signal.throwIfAborted()
      data = readState(raw)
      if (command?.action === 'start' && stopReason(data) === 'STOP_LOSS') outcome = 'halted'
      else if (command) outcome = confirmed(data,command) ? 'confirmed' : 'unknown'
      else if (!action || outcome === 'confirmed' || outcome === 'halted') {
        action = null
        outcome = null
      }
    } catch (error) {
      if (ticket !== current) return
      data = null
      if (!command && outcome !== 'unknown') action = null
      outcome = error?.message === 'denied' ? 'denied' :
        error?.message === 'scope' ? 'scope' : 'unknown'
    } finally {
      clearTimeout(timeout)
      if (ticket === current) {
        ticket = null
        render()
      }
    }
  }
  function suspend() {
    visible = false
    ticket?.abort()
    ticket = data = null
    if (outcome === 'pending') outcome = 'unknown'
    render()
  }
  return {update,suspend,resume() { visible = true; return update() }}
}
