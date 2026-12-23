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

type Commit = (state: Display, beforeNavigate: () => void) => void

// No authority is wired into the offline page. Only the isolated tests supply
// a verifier. A blank first render is mandatory even when a prior K is known.
export function accountPage(commit: Commit, authority?: Authority) {
  let active = true
  let epoch = -1
  let invalidThrough = -1
  let pending: symbol | undefined
  let armed: symbol | undefined
  let cancel: (() => void) | undefined

  // The only valid origin for a delayed notice is a signal previously
  // withdrawn on this page. Neither an epoch number nor a peer signal suffices.
  const verified = new WeakMap<AbortSignal, number>()
  const closed = new WeakMap<AbortSignal, number>()
  let local: Coverage | undefined
  function withdraw() {
    if (local && verified.get(local.signal) === local.epoch) closed.set(local.signal, local.epoch)
    invalidThrough = Math.max(invalidThrough, epoch)
  }
  function lost() {
    if (!local?.signal.aborted) return
    clear('offline')
  }
  function track(proof: Coverage) {
    if (local?.signal === proof.signal && local.epoch === proof.epoch) return
    local?.signal.removeEventListener('abort', lost)
    local = {signal:proof.signal, epoch:proof.epoch}
    epoch = proof.epoch
    // Remain subscribed through pending reads, rejection and suspension.
    local.signal.addEventListener('abort', lost, {once:true})
  }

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
      track(proof)
      signal = proof.signal
      check = authority.startCheck(proof)
    } catch {
      return () => undefined
    }
    return response => {
      if (signal.aborted) return
      let grant: ReturnType<typeof check>
      let now: number
      try {
        grant = check(response)
        if (grant?.signal !== signal || !grant.valid()) return
        now = authority.now()
      } catch {
        return
      }
      const {deadline, clearBound, valid: currentGrant} = grant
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
        const stop = schedule(delay, () => {
          if (armed === key) clear('expiry')
        })
        cancel = stop
      } catch {
        disarm()
        return
      }
      return () => {
        try {
          const time = authority.now()
          if (!Number.isSafeInteger(time) || time < now || time >= clearAt ||
              !currentGrant() || armed !== key || signal.aborted) return false
          verified.set(signal, epoch)
          return true
        } catch {
          return false
        }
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
  function verifiedOldNotice(notice: Coverage) {
    try {
      if (!local || !Number.isSafeInteger(notice.epoch) || !notice.signal.aborted || closed.get(notice.signal) !== notice.epoch
        || notice.epoch >= epoch || epoch <= invalidThrough || !active || !armed) return false
      const current = authority?.coverage?.()
      return current?.epoch === epoch && current.signal === local.signal
        && !current.signal.aborted && !!reader.current().snapshot
    } catch {
      return false
    }
  }
  function clear(reason: 'offline' | 'revoke' | 'suspend' | 'restore' | 'expiry', notice?: Coverage) {
    if (reason === 'offline' || reason === 'revoke') {
      if (notice && verifiedOldNotice(notice)) return
      withdraw()
    }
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
