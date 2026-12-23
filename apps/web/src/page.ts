import {readCycle, type Display, type Observation} from './status.ts'

type Schedule = (delay: number, expire: () => void) => () => void
type Coverage = {readonly epoch: number, readonly signal: AbortSignal}
type Authority = {
  now: () => number
  schedule?: Schedule
  // Independent, page-local proof covering this read through its cutoff.
  // Abort synchronously on loss of continuity. A delayed network event or
  // a peer's signal cannot provide this guarantee. Omit if unprovable.
  coverage?: () => Coverage | undefined
  startCheck: (proof: Coverage) => (response: Observation) => {
    signal: AbortSignal
    valid: () => boolean
    deadline: number   // Earliest permission, freshness or snapshot cutoff, UTC ms.
    clearBound: number // Independently established upper bound, never from the body.
  } | undefined
}

const scheduleExpiry: Schedule = (delay, expire) => {
  const timer = setTimeout(expire, delay)
  return () => clearTimeout(timer)
}

// No authority is wired into the offline page. Only the isolated tests supply
// a verifier. A blank first render is mandatory even when a prior K is known.
export function accountPage(commit: (state: Display) => void, authority?: Authority) {
  let active = true
  let epoch = -1
  let invalidThrough = -1
  let pending: symbol | undefined
  let armed: symbol | undefined
  let cancel: (() => void) | undefined

  function disarm() {
    armed = undefined
    cancel?.()
    cancel = undefined
  }

  const reader = readCycle(() => {
    if (!authority) return () => undefined
    let signal: AbortSignal
    let check: ReturnType<Authority['startCheck']>
    try {
      const proof = authority.coverage?.()
      if (!proof || !Number.isSafeInteger(proof.epoch) || proof.epoch < epoch
          || proof.epoch <= invalidThrough || !(proof.signal instanceof AbortSignal)
          || proof.signal.aborted) return () => undefined
      epoch = proof.epoch
      signal = proof.signal
      check = authority.startCheck(proof)
    } catch {
      return () => undefined
    }
    return response => {
      if (signal.aborted) return
      const grant = check(response)
      if (grant?.signal !== signal || !grant.valid()) return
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
      const lost = () => {
        if (armed === key) clear('offline')
      }
      try {
        signal.addEventListener('abort', lost, {once:true})
        const stop = schedule(delay, () => {
          if (armed === key) clear('expiry')
        })
        cancel = () => {
          signal.removeEventListener('abort', lost)
          stop()
        }
      } catch {
        signal.removeEventListener('abort', lost)
        disarm()
        return
      }
      return () => {
        const time = authority.now()
        return armed === key && !signal.aborted && Number.isSafeInteger(time)
          && now <= time && time < clearAt && grant.valid()
      }
    }
  })

  function paint() {
    const state = reader.current()
    if (!state.snapshot) disarm()
    commit(state)
  }
  function clear(reason: 'offline' | 'revoke' | 'suspend' | 'restore' | 'expiry') {
    if (reason === 'offline' || reason === 'revoke') invalidThrough = epoch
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
