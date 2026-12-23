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

type Commit = (state: Display, beforeNavigate: () => void, origin?: Observation) => void

// No authority is wired into the offline page. Only the isolated tests supply
// a verifier. A blank first render is mandatory even when a prior K is known.
export function accountPage(commit: Commit, authority?: Authority) {
  let active = true
  let epoch = -1
  let invalidThrough = -1
  let pending: symbol | undefined
  let armed: symbol | undefined
  let cancel: (() => void) | undefined

  const origins = new WeakMap<object, Observation>()
  // The only valid origin for a delayed notice is a signal previously
  // withdrawn on this page. Neither an epoch number nor a peer signal suffices.
  const closed = new WeakMap<AbortSignal, number>()
  let local: Coverage | undefined
  let candidate: Coverage | undefined
  // A pending abort must prevent a same-epoch retry, but an unverified
  // high number must never become the lower bound for local authorization.
  const interrupted = new Set<number>()
  // A rejected ticket ends a read, not observation of the signal. Keep
  // observations across missing or misrouted retries until a verified handoff.
  const watching = new Map<AbortSignal, number>()
  function withdraw() {
    for (const n of watching.values()) interrupted.add(n)
    retireObservers()
    if (local) closed.set(local.signal, local.epoch)
    invalidThrough = Math.max(invalidThrough, epoch)
  }
  function lost(event: Event) {
    const signal = event.currentTarget
    if (!(signal instanceof AbortSignal) || !signal.aborted) return
    const n = watching.get(signal)
    if (n === undefined) return
    watching.delete(signal)
    interrupted.add(n)
    // A rejected foreign signal must not cancel a different pending epoch.
    if (local?.signal === signal || candidate?.signal === signal || candidate?.epoch === n)
      clear('offline')
  }
  function retireObservers(keep?: AbortSignal) {
    for (const signal of watching.keys()) {
      if (signal === keep) continue
      signal.removeEventListener('abort', lost)
      watching.delete(signal)
    }
  }
  function track(proof: Coverage) {
    candidate = {signal:proof.signal, epoch:proof.epoch}
    watching.set(proof.signal, proof.epoch)
    proof.signal.addEventListener('abort', lost, {once:true})
  }
  function promote(proof: Coverage) {
    retireObservers(proof.signal)
    local = proof
    epoch = proof.epoch
    candidate = undefined
    for (const n of interrupted) if (n < epoch) interrupted.delete(n)
  }

  let cancelling = false
  let cancellationFailure: {cause: unknown} | undefined
  function disarm() {
    const stop = cancel
    armed = undefined
    cancel = undefined
    return stop
  }
  function release(stop: (() => void) | undefined) {
    if (!stop) return
    cancelling = true
    try {
      stop()
    } catch (cause) {
      cancellationFailure ??= {cause}
      pending = undefined
    } finally {
      cancelling = false
    }
  }

  const reader = readCycle(() => {
    if (!authority) return () => undefined
    let signal: AbortSignal
    let check: ReturnType<Authority['startCheck']>
    try {
      const proof = authority.coverage?.()
      if (!proof || !Number.isSafeInteger(proof.epoch) || proof.epoch < epoch
          || proof.epoch <= invalidThrough || interrupted.has(proof.epoch) || !(proof.signal instanceof AbortSignal)
          || proof.signal.aborted) return () => undefined
      track(proof)
      signal = proof.signal
      check = authority.startCheck(proof)
    } catch {
      return () => undefined
    }
    return response => {
      const proof = candidate
      if (!proof || proof.signal !== signal || signal.aborted || cancellationFailure) return
      let grant: ReturnType<typeof check>
      let now: number
      try {
        grant = check(response)
        if (grant?.signal !== signal || !grant.valid()) return
        now = authority.now()
      } catch {
        return
      }
      if (candidate !== proof || signal.aborted || interrupted.has(proof.epoch)) return
      promote(proof)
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
        if (armed !== key) {
          release(stop)
          return
        }
        cancel = stop
      } catch {
        release(disarm())
        return
      }
      return () => {
        try {
          const time = authority.now()
          if (!Number.isSafeInteger(time) || time < now || time >= clearAt ||
              !currentGrant() || armed !== key || signal.aborted) return false
          return true
        } catch {
          return false
        }
      }
    }
  }, origins)

  // A timer or revocation notice may still be queued. Withdraw an invalid
  // display synchronously, without starting a read or moving the deadline.
  function beforeNavigate() {
    const state = reader.current()
    if (armed !== undefined && !state.snapshot) publish(state)
  }
  function publish(state: Display) {
    if (state.snapshot) {
      commit(state, beforeNavigate, origins.get(state.snapshot))
      return
    }
    // Invalidate the alarm and detach its handle before calling out. Even
    // a broken scheduler must see an already blank display on cancellation.
    const stop = disarm()
    try {
      commit(state, beforeNavigate)
    } finally {
      release(stop)
    }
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
    // Suspension drops the completion but retains continuity observations.
    candidate = undefined
    pending = undefined
    if (reason === 'revoke') reader.revoke()
    else reader.disconnect()
    paint()
  }
  paint()

  return {
    clear,
    repaint: paint,
    get cancellationFailure() { return cancellationFailure },
    begin() {
      if (!active || !authority || cancelling || cancellationFailure) return
      candidate = undefined
      const token = pending = Symbol()
      const accept = reader.begin()
      paint()
      return (response: Observation) => {
        if (pending !== token) return
        pending = undefined
        accept(response)
        candidate = undefined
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
