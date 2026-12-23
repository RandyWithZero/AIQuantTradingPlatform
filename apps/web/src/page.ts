import {readCycle, type Display, type Observation} from './status.ts'

type Schedule = (delay: number, expire: () => void) => () => void
type Authority = {
  now: () => number
  schedule?: Schedule
  startCheck: () => (response: Observation) => {
    valid: () => boolean
    deadline: number   // Earliest permission, freshness or snapshot cutoff, UTC ms.
    clearBound: number // Independently established upper bound, never from the body.
  } | undefined
}

const scheduleExpiry: Schedule = (delay, expire) => {
  const timer = setTimeout(expire, delay)
  return () => clearTimeout(timer)
}

type Commit = (state: Display, beforeNavigate: () => void) => void

// No authority is wired into the offline page. Only the isolated tests supply
// a verifier. A blank first render is mandatory even when a prior K is known.
export function accountPage(commit: Commit, authority?: Authority) {
  let active = true
  let pending: symbol | undefined
  let armed: symbol | undefined
  let cancel: (() => void) | undefined

  function disarm() {
    armed = undefined
    cancel?.()
    cancel = undefined
  }

  const reader = readCycle(() => {
    const check = authority?.startCheck()
    return response => {
      const grant = check?.(response)
      if (!authority || !grant || !grant.valid()) return
      const {deadline, clearBound} = grant
      const now = authority.now()
      if (![now, deadline, clearBound].every(Number.isSafeInteger)
        || now < 0 || clearBound < 0 || clearBound >= deadline) return
      const clearAt = deadline - clearBound
      const delay = clearAt - now
      if (delay <= 0 || delay > 0x7fffffff) return

      // Arm before publishing. A queued callback from an older read must
      // never clear a newer snapshot, even if cancellation came too late.
      const key = armed = Symbol()
      const schedule = authority.schedule ?? scheduleExpiry
      try {
        cancel = schedule(delay, () => {
          if (armed === key) clear('expiry')
        })
      } catch {
        disarm()
        return
      }
      return () => {
        const time = authority.now()
        return armed === key && Number.isSafeInteger(time)
          && now <= time && time < clearAt && grant.valid()
      }
    }
  })

  // A timer or revocation notice may still be queued. Withdraw an invalid
  // display synchronously, without starting a read or moving the deadline.
  function beforeNavigate() {
    const state = reader.current()
    if (armed !== undefined && !state.snapshot) publish(state)
  }
  function publish(state: Display) {
    if (!state.snapshot) disarm()
    commit(state, beforeNavigate)
  }
  function paint() {
    publish(reader.current())
  }
  function clear(reason: 'offline' | 'revoke' | 'suspend' | 'restore' | 'expiry') {
    if (reason === 'suspend') active = false
    if (reason === 'restore') active = true
    pending = undefined
    if (reason === 'revoke') reader.revoke()
    else reader.disconnect()
    paint()
  }
  paint()

  return {
    clear,
    repaint: paint,
    begin() {
      if (!active || !authority) return
      const token = pending = Symbol()
      const accept = reader.begin()
      paint()
      return (response: Observation) => {
        if (pending !== token) return
        pending = undefined
        accept(response)
        paint()
      }
    },
  }
}

// Lifecycle events can withdraw a display, never authorize a read. A callback
// cannot prove the last visible pixel was removed by an upstream deadline.
export function bindPage(page: ReturnType<typeof accountPage>, win: Window, doc: Document) {
  const suspend = () => page.clear('suspend')
  const restore = () => page.clear(doc.visibilityState === 'visible' ? 'restore' : 'suspend')
  win.addEventListener('offline', () => page.clear('offline'))
  win.addEventListener('pagehide', suspend)
  win.addEventListener('pageshow', event => { if (event.persisted) restore() })
  doc.addEventListener('visibilitychange', restore)
  doc.addEventListener('freeze', suspend)
  doc.addEventListener('resume', restore)
  if (doc.visibilityState !== 'visible') suspend()
}
