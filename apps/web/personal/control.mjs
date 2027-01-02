import {canApplyConfig,confirmed,LedgerMismatch,permitted,readState,sameConfig,stopReason,stoppedLabel} from './state.mjs'
import {exitBasis,exitProblem,exitResult,reasonLabel} from './exit.mjs'

export function runStatus({data,busy,action,outcome},t) {
  if (!data) return {title:busy ? t('reading') : t('unavailable'),warning:t('verifyOnReturn')}
  const state = {
    PAUSED:t('paused'), RUNNING:t('running'), STOPPED:stoppedLabel(data,t),
    COMPLETE:t('complete'), REVIEW:t('review'),
  }
  // A later snapshot describes the current run. It cannot confirm a lost stop receipt.
  const inconsistent = data.status === 'STOPPED' && data.allowed_actions.length > 0
  const verify = outcome === 'unknown' && (action !== 'stop' || inconsistent)
  return {title:'SIMULATOR / A · '+state[data.status],warning:verify ? t('verifyAfterAction') : null}
}

export function controlNotice({action,outcome,reason},t) {
  if (!action || !outcome || (action === 'exit' && outcome === 'unknown')) return null
  if (action === 'stop' && outcome === 'unknown') return t('stopReceiptUnknown')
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
    conflict:action === 'configure' ? t('saveConflict') : t('startConflict'),
    unknown:action === 'start' && reason === 'CONFIG_CHANGED' ? t('startMismatch') : t('outcomeUnknown'),
    scope:t('scope'),
  }
  return labels[action]+' · '+results[outcome]
}

export function readNotice(readError,t) {
  if (readError === 'fees') return t('feeMismatch')
  if (readError === 'cash') return t('cashMismatch')
  if (readError === 'pnl') return t('pnlMismatch')
  if (readError === 'trades') return t('tradeStatsMismatch')
  if (readError === 'denied') return t('readDenied')
  if (readError === 'scope') return t('scope')
  return null
}

const hex = bytes => Array.from(bytes,b => b.toString(16).padStart(2,'0')).join('')

export async function request(command,signal) {
  if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
  const read = command ? null : hex(crypto.getRandomValues(new Uint8Array(16)))
  const response = await fetch(command ? '/api/control' : '/api/state',{
    signal,cache:'no-store',mode:'same-origin',redirect:'error',credentials:'omit',
    ...(command ? {method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(command)} : {headers:{'X-State-Read':read}}),
  })
  return readResponse(command,response,read)
}

export async function readResponse(command,response,read) {
  if (['start','configure'].includes(command?.action) && response.status === 409 &&
      (await response.json())?.error === 'CONFIG_CHANGED') throw new Error('conflict')
  if (response.status !== 200) throw new Error([400,403,409,422].includes(response.status) ? 'denied' : 'unknown')
  if (command) return response.json()
  // Bind the entire wire representation to this GET before decoding it. A new
  // read of an unchanged account can legitimately have an identical body.
  const proof = response.headers.get('X-State-Proof')
  if (!/^[0-9a-f]{32}$/.test(read) || !/^[0-9a-f]{64}$/.test(proof)) throw new Error('unknown')
  const bytes = new Uint8Array(await response.arrayBuffer())
  const input = new Uint8Array(read.length + bytes.length)
  input.set(new TextEncoder().encode(read))
  input.set(bytes,read.length)
  const digest = await crypto.subtle.digest('SHA-256',input)
  if (hex(new Uint8Array(digest)) !== proof) throw new Error('unknown')
  return JSON.parse(new TextDecoder('utf-8',{fatal:true}).decode(bytes))
}

// At most one current read. A newer action supersedes a poll; no action is retried.
export function controller(send,paint) {
  let data = null
  let draft = null
  let draftLost = false
  let readError = null
  let ledgerFault = null
  let ticket = null
  let action = null
  let outcome = null
  let reason = null
  let unresolved = null
  let exitCheck = null
  const submitted = new Set()
  let visible = true
  const canStop = () => permitted(data,'stop') || ledgerFault?.canStop === true
  const render = () => paint({data,draft,draftLost,action,outcome,reason,exitCheck,busy:!!ticket,
    readError:ledgerFault?.field ?? readError,stopAllowed:canStop(),
    exitPending:!!unresolved,exitUsed:submitted.has(data?.exit_id)})

  function retireConflict() {
    if (outcome === 'conflict') action = outcome = reason = null
  }

  // Capture the displayed fields once. A poll may invalidate an edit, never rebase it.
  function edit(shown,key,value) {
    if (!permitted(data,'configure') || unresolved || outcome === 'pending') return
    if (!sameConfig(shown,data.config)) return
    draftLost = false
    if (key === null) draft = null
    else {
      const base_config = draft?.base_config ?? {...shown}
      const config = {...(draft?.config ?? base_config),[key]:value}
      draft = sameConfig(config,base_config) ? null : {action:'configure',base_config,config}
      if (draft && canApplyConfig(data,config)) retireConflict()
    }
    render()
  }
  // A poll retires snapshot-specific notices, never decides an earlier POST.
  function clearCompletedReceipt() {
    if (['confirmed','halted','filled','rejected'].includes(outcome)) action = outcome = reason = null
  }
  async function update(command) {
    if (!visible) return
    if (command) {
      if (command.action === 'stop' ? !canStop() : !permitted(data,command.action)) return
      if (ticket && action && outcome === 'pending' &&
          (command.action !== 'stop' || action === 'stop')) return
      if (unresolved && command.action !== 'stop') return
      if (draft && command.action === 'start') return
      if (command.action === 'start' || command.action === 'configure') {
        const saving = command.action === 'configure'
        const expected = saving ? command.base_config : command.config
        // Never substitute a newer poll for the settings on the clicked render.
        if (!sameConfig(data.config,expected)) {
          action = command.action
          outcome = 'conflict'
          reason = null
          draftLost = false
          render()
          return
        }
        if (saving && !canApplyConfig(data,command.config)) return
        command = saving ? {action:'configure',base_config:{...expected},config:{...command.config}} :
          {action:'start',config:{...expected}}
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
      ledgerFault = null
      // Keep the notice across identical polls only. Neither a new decision ID
      // nor different evidence under the same ID inherits an earlier check.
      if (exitCheck && JSON.stringify(data) !== JSON.stringify(next)) exitCheck = null
      data = next
      if (draft && !sameConfig(data.config,draft.base_config)) {
        draft = null
        draftLost = !command
        // A poll can discard an incomplete draft before its first valid edit.
        if (draftLost) retireConflict()
      }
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
      ledgerFault = error instanceof LedgerMismatch ? error : null
      data = null
      draft = null
      draftLost = false
      exitCheck = null
      const failure = error?.message === 'denied' ? 'denied' :
        error?.message === 'scope' ? 'scope' : 'unknown'
      if (!command) {
        readError = failure
        clearCompletedReceipt()
        return
      }
      if (command.action === 'exit' && failure === 'denied') unresolved = null
      outcome = ['start','configure'].includes(command.action) && error?.message === 'conflict' ? 'conflict' : failure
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
    ticket = data = draft = null
    ledgerFault = null
    draftLost = false
    readError = null
    exitCheck = null
    // A mismatched start receipt survives hiding the snapshot, just as it survives a poll.
    if (action !== 'start' || outcome !== 'unknown' || reason !== 'CONFIG_CHANGED') reason = null
    if (outcome === 'pending') outcome = 'unknown'
    else if (action === 'exit' && !unresolved) action = outcome = null
    render()
  }
  return {edit,update,suspend,resume() { visible = true; return update() }}
}
