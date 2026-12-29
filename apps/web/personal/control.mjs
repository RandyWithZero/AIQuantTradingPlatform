import {confirmed,permitted,readState,stopReason,validConfig} from './state.mjs'
import {exitProblem,exitResult,sharesHeld} from './exit.mjs'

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
  let reason = null
  let unresolved = null
  const submitted = new Set()
  let visible = true
  const render = () => paint({data,action,outcome,reason,busy:!!ticket,
    exitPending:!!unresolved,exitUsed:submitted.has(data?.exit_id)})
  async function update(command) {
    if (!visible) return
    if (command) {
      if (!permitted(data,command.action) || (command.action === 'configure' && !validConfig(command.config))) return
      if (ticket && action && outcome === 'pending' &&
          (command.action !== 'stop' || action === 'stop')) return
      if (unresolved && command.action !== 'stop') return
      if (command.action === 'exit') {
        const {exit_id,qty} = command
        if (exit_id !== data.exit_id || submitted.has(exit_id) || exitProblem(data,qty)) return
        command = {action:'exit',exit_id,qty}
        submitted.add(exit_id)
        unresolved = {exit_id,qty,route:data.config.route,shares:sharesHeld(data)}
      }
      action = command.action
      outcome = 'pending'
      reason = null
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
      const result = unresolved && exitResult(data,unresolved)
      if (result) unresolved = null
      if (command?.action === 'exit') {
        outcome = result?.outcome ?? 'unknown'
        reason = result?.reason ?? null
      } else if (command?.action === 'start' && stopReason(data) === 'STOP_LOSS') outcome = 'halted'
      else if (command) outcome = confirmed(data,command) ? 'confirmed' : 'unknown'
      else if (!action || ['confirmed','halted','filled','rejected'].includes(outcome)) {
        action = null
        outcome = null
        reason = null
      }
    } catch (error) {
      if (ticket !== current) return
      data = null
      reason = null
      if (command?.action === 'exit' && error?.message === 'denied') unresolved = null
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
    reason = null
    if (outcome === 'pending') outcome = 'unknown'
    else if (action === 'exit' && !unresolved) action = outcome = null
    render()
  }
  return {update,suspend,resume() { visible = true; return update() }}
}
