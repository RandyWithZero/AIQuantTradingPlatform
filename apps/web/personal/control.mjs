import {canApplyConfig,confirmed,permitted,readState,sameConfig,stopReason} from './state.mjs'
import {exitBasis,exitProblem,exitResult,reasonLabel} from './exit.mjs'

export function controlNotice({action,outcome,reason},t) {
  if (!action || !outcome || (action === 'exit' && outcome === 'unknown')) return null
  const labels = {
    start:t('start'),pause:t('pause'),stop:t('stop'),
    configure:t('apply'),exit:t('reduce'),
  }
  const results = {
    pending:t('pending'), confirmed:t('confirmed'),
    filled:t('booked'),
    rejected:t('rejectedSale')+' · '+reasonLabel(reason,t),
    halted:action === 'exit' ? t('priorityStop') : t('resumeStop'),
    denied:t('requestFailed'),
    conflict:t('startConflict'),
    unknown:action === 'start' && reason === 'CONFIG_CHANGED' ? t('startMismatch') : t('outcomeUnknown'),
    scope:t('scope'),
  }
  return labels[action]+' · '+results[outcome]
}

export function readNotice(readError,t) {
  if (readError === 'denied') return t('readDenied')
  if (readError === 'scope') return t('scope')
  return null
}

export async function request(command,signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const response = await fetch(command ? '/api/control' : '/api/state',{
    signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
    ...(command ? {method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(command)} : {}),
  })
  return readResponse(command,response)
}

export async function readResponse(command,response) {
  if (command?.action === 'start' && response.status === 409 &&
      (await response.json())?.error === 'CONFIG_CHANGED') throw new Error('conflict')
  if (response.status !== 200) throw new Error([400,403,409,422].includes(response.status) ? 'denied' : 'unknown')
  return response.json()
}

// At most one current read. A newer action supersedes a poll; no action is retried.
export function controller(send,paint) {
  let data = null
  let readError = null
  let ticket = null
  let action = null
  let outcome = null
  let reason = null
  let unresolved = null
  let exitCheck = null
  const submitted = new Set()
  let visible = true
  const render = () => paint({data,readError,action,outcome,reason,exitCheck,busy:!!ticket,
    exitPending:!!unresolved,exitUsed:submitted.has(data?.exit_id)})
  // A poll retires snapshot-specific notices, never decides an earlier POST.
  function clearCompletedReceipt() {
    if (['confirmed','halted','filled','rejected'].includes(outcome)) action = outcome = reason = null
  }
  async function update(command) {
    if (!visible) return
    if (command) {
      if (!permitted(data,command.action)) return
      if (command.action === 'configure' && !canApplyConfig(data,command.config)) return
      if (ticket && action && outcome === 'pending' &&
          (command.action !== 'stop' || action === 'stop')) return
      if (unresolved && command.action !== 'stop') return
      if (command.action === 'start') {
        // Never substitute a newer poll for the settings on the clicked render.
        if (!sameConfig(data.config,command.config)) {
          action = 'start'
          outcome = 'conflict'
          reason = null
          render()
          return
        }
        command = {action:'start',config:{...command.config}}
      }
      if (command.action === 'exit') {
        const {exit_id,qty} = command
        if (exit_id !== data.exit_id || submitted.has(exit_id) || exitProblem(data,qty)) return
        command = {action:'exit',exit_id,qty}
        submitted.add(exit_id)
        unresolved = {exit_id,qty,...exitBasis(data)}
      }
      exitCheck = null
      action = command.action
      outcome = 'pending'
      reason = null
    } else if (ticket) return

    ticket?.abort()
    const current = new AbortController()
    ticket = current
    readError = null
    const timeout = setTimeout(() => current.abort(),5000)
    render()
    try {
      const raw = await send(command,current.signal)
      if (ticket !== current) return
      current.signal.throwIfAborted()
      const next = readState(raw)
      // Keep the notice across identical polls only. Neither a new decision ID
      // nor different evidence under the same ID inherits an earlier check.
      if (exitCheck && JSON.stringify(data) !== JSON.stringify(next)) exitCheck = null
      data = next
      const result = unresolved && exitResult(data,unresolved)
      if (result) {
        // A later snapshot can settle the sale without acknowledging its POST
        // or changing the outcome of an intervening emergency stop.
        if (command?.action !== 'exit') exitCheck = {exit_id:unresolved.exit_id,...result}
        unresolved = null
      }
      if (command?.action === 'exit') {
        outcome = result?.outcome ?? 'unknown'
        reason = result?.reason ?? null
      } else if (command?.action === 'start' && !sameConfig(data.config,command.config)) {
        // Keep the verified state and emergency controls, but do not credit this POST.
        outcome = 'unknown'
        reason = 'CONFIG_CHANGED'
      } else if (command?.action === 'start' && stopReason(data) === 'STOP_LOSS') outcome = 'halted'
      else if (command) outcome = confirmed(data,command) ? 'confirmed' : 'unknown'
      else clearCompletedReceipt()
    } catch (error) {
      if (ticket !== current) return
      data = null
      exitCheck = null
      const failure = error?.message === 'denied' ? 'denied' :
        error?.message === 'scope' ? 'scope' : 'unknown'
      if (!command) {
        readError = failure
        clearCompletedReceipt()
        return
      }
      if (command.action === 'exit' && failure === 'denied') unresolved = null
      outcome = command.action === 'start' && error?.message === 'conflict' ? 'conflict' : failure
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
    readError = null
    exitCheck = null
    reason = null
    if (outcome === 'pending') outcome = 'unknown'
    else if (action === 'exit' && !unresolved) action = outcome = null
    render()
  }
  return {update,suspend,resume() { visible = true; return update() }}
}
