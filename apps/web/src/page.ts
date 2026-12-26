import {readCycle, type Display, type Observation} from './status.ts'

type Schedule = (delay: number, expire: () => void) => () => void
type Coverage = {readonly epoch: number, readonly signal: AbortSignal}
type Authority = {
  now: () => number
  schedule?: Schedule
  // The offered proof may be misrouted. Only the page's own verifier can
  // identify its stream independently of the offer, even before a first grant.
  coverage?: () => Coverage | undefined
  // Must abort synchronously on loss. Omit if local ownership is unprovable.
  localCoverage?: () => Coverage | undefined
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

// One synchronous display domain, one generation. A source verdict alone
// cannot authorize an exception. Separate tabs must omit coverage.
type PairProof = {
  A: Coverage
  B: Coverage
  // Independently verify the host's loss ID at abort and again at delivery.
  localOnly: (lost: Coverage, event: 'abort' | 'offline' | 'revoke') => symbol | undefined
}
type Loss = 'offline' | 'revoke'
type Delivery = {issued: symbol, received?: symbol}
type Issue = (reason: Loss) => {id: symbol, deliver: (received?: symbol) => void}
type Host = {
  lifetime: AbortSignal
  // The owner must withdraw synchronously BEFORE either root can be removed.
  // A DOM observation after removal cannot supply this contract.
  beforeDetach: (a: Element, b: Element) => AbortSignal | undefined
}

// The mounting host owns both sinks and a separate synchronous withdrawal
// channel. Never obtain the host or its event issuer from the read verifier.
export function accountPair(roots: {A: Element, B?: Element | null}, proof?: PairProof, host?: Host) {
  const stop = new AbortController()
  const hidden = (commit: Commit) => createPage(commit,undefined,{
    stop:stop.signal, lose:()=>stop.abort(),
  })
  const valid = (p?: Coverage) => p && Number.isSafeInteger(p.epoch) && p.epoch >= 0
    && p.signal instanceof AbortSignal && !p.signal.aborted
  const {A,B} = roots
  const lifetime = host?.lifetime
  const denied = {A:hidden, B:hidden, issue:undefined, closed:stop.signal}
  const ownerDocument = A?.ownerDocument
  const connected = () => !!ownerDocument && A !== B && A.isConnected && B?.isConnected &&
    A.ownerDocument === ownerDocument && B.ownerDocument === ownerDocument
  if (!host || !B || !proof || !valid(proof.A) || !valid(proof.B) || proof.A.signal === proof.B.signal
      || typeof proof.localOnly !== 'function' || !connected()
      || !(lifetime instanceof AbortSignal) || lifetime.aborted
      || lifetime === proof.A.signal || lifetime === proof.B.signal)
    return denied

  let removal: AbortSignal | undefined
  try {
    removal = host.beforeDetach(A,B)
  } catch {
    return denied
  }
  if (!(removal instanceof AbortSignal) || removal.aborted || lifetime.aborted || !connected()
      || removal === proof.A.signal || removal === proof.B.signal) return denied

  // This latch can only remove displays. It never changes either authority,
  // supplies a read grant, or forwards a peer's explicit notice.
  lifetime.addEventListener('abort', () => stop.abort(), {once:true})
  removal.addEventListener('abort', () => stop.abort(), {once:true})
  const attached = new Set<AbortSignal>()
  const issue: Partial<Record<'A' | 'B', Issue>> = {}
  function bind(name: 'A' | 'B', {signal,epoch}: Coverage) {
    let current: {id: symbol, reason: Loss} | undefined
    let pendingNotice: symbol | undefined
    function lose(event: 'abort' | Loss, delivery?: Delivery) {
      if (stop.signal.aborted) return
      // Consume before calling out. A standing registration cannot renew it.
      const expected = pendingNotice
      pendingNotice = undefined
      const issued = current
      if (event !== 'abort') current = undefined
      try {
        const id = signal.aborted ? proof?.localOnly({signal,epoch},event) : undefined
        if (connected() && issued && id === issued.id) {
          if (event === 'abort') {
            pendingNotice = id
            return
          }
          if (delivery && event === issued.reason && id === expected &&
              delivery.issued === expected && delivery.received === expected) return
        }
      } catch { /* Unknown scope closes the pair. */ }
      stop.abort()
    }
    signal.addEventListener('abort', () => lose('abort'), {once:true})
    return (commit: Commit, authority: Authority) => {
      if (stop.signal.aborted || signal.aborted) return hidden(commit)
      function pinned() {
        const owner = authority.localCoverage?.()
        if (connected() && owner?.signal === signal && owner.epoch === epoch) return owner
      }
      try {
        if (!attached.has(signal) && pinned()) attached.add(signal)
        else return hidden(commit)
      } catch {
        return hidden(commit)
      }
      const page = createPage(commit, {...authority, localCoverage: () =>
        attached.size === 2 ? pinned() : undefined}, {stop:stop.signal, lose})
      const notify = page.clear
      // Only the host keeps the delivery closure. The verifier sees an ID,
      // never the capability to identify an unrelated delivery as this one.
      issue[name] = reason => {
        const id = Symbol('local loss')
        current = {id,reason}
        return {id, deliver(received) {
          notify(reason,undefined,{issued:id,received})
        }}
      }
      // Browser lifecycle and ordinary notifications cannot present a raw ID.
      page.clear = (reason,notice) => notify(reason,notice)
      return page
    }
  }
  return {A:bind('A',proof.A), B:bind('B',proof.B), issue, closed:stop.signal}
}

// No authority is wired into the offline page. Only the isolated tests supply
// a verifier. A blank first render is mandatory even when a prior K is known.
export function accountPage(commit: Commit, authority?: Authority) {
  return createPage(commit, authority)
}

function createPage(commit: Commit, authority?: Authority, pair?: {
  stop: AbortSignal
  lose: (reason: Loss, delivery?: Delivery) => void
}) {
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
  // A rejected ticket ends a read, not the page's continuity observation.
  // No unverified offer (including one reusing the exact signal) can rekey it.
  let watching: Coverage | undefined
  function matches(a: Coverage | undefined, b: Coverage) {
    return a !== undefined && a.signal === b.signal && a.epoch === b.epoch && !b.signal.aborted
  }
  function withdraw() {
    if (watching) {
      invalidThrough = Math.max(invalidThrough, watching.epoch)
      watching.signal.removeEventListener('abort', lost)
      watching = undefined
    }
    if (local) closed.set(local.signal, local.epoch)
    invalidThrough = Math.max(invalidThrough, epoch)
  }
  function lost() {
    if (watching?.signal.aborted) clear('offline')
  }
  function track(owner: Coverage) {
    if (watching && !matches(watching,owner)) return false
    if (!watching) {
      watching = {signal:owner.signal, epoch:owner.epoch}
      watching.signal.addEventListener('abort', lost, {once:true})
    }
    return true
  }
  function promote(proof: Coverage) {
    local = proof
    epoch = proof.epoch
    candidate = undefined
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
    let offer: Coverage
    let check: ReturnType<Authority['startCheck']>
    try {
      const owner = authority.localCoverage?.()
      if (!owner || !Number.isSafeInteger(owner.epoch) || owner.epoch < epoch
          || owner.epoch <= invalidThrough || !(owner.signal instanceof AbortSignal)
          || owner.signal.aborted || !track(owner)) return () => undefined
      const proof = authority.coverage?.()
      if (!proof || !Number.isSafeInteger(proof.epoch) || proof.epoch < 0
          || !(proof.signal instanceof AbortSignal) || proof.signal.aborted
          || !matches(watching,owner)) return () => undefined
      offer = {signal:proof.signal, epoch:proof.epoch}
      candidate = {signal:owner.signal, epoch:owner.epoch}
      check = authority.startCheck(offer)
    } catch {
      return () => undefined
    }
    return response => {
      const proof = candidate
      if (!proof || !matches(watching,proof) || cancellationFailure) return
      const {signal} = proof
      let grant: ReturnType<typeof check>
      let now: number
      try {
        if (!matches(authority.localCoverage?.(),proof)) return
        grant = check(response)
        if (!matches(offer,proof) || grant?.signal !== signal || !grant.valid()) return
        now = authority.now()
      } catch {
        return
      }
      if (candidate !== proof || !matches(watching,proof)) return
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
              !currentGrant() || !matches(authority.localCoverage?.(),proof) ||
              armed !== key || signal.aborted) return false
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
      // Revalidate the displayed grant, local binding and original deadline.
      // An offer for a future read has no bearing on this notice.
      return local.epoch === epoch && matches(watching,local) && !!reader.current().snapshot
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
  const stopHere = () => clear('offline')
  pair?.stop.addEventListener('abort', stopHere, {once:true})
  function notify(reason: Parameters<typeof clear>[0], notice?: Coverage, delivery?: Delivery) {
    if (pair && (reason === 'offline' || reason === 'revoke')) {
      // The caller commits its own label exactly once. The latch withdraws
      // the peer synchronously even if neither underlying signal has aborted.
      pair.stop.removeEventListener('abort', stopHere)
      pair.lose(reason,delivery)
    }
    clear(reason, notice)
  }
  paint()

  return {
    clear: pair ? notify : clear,
    repaint: paint,
    get cancellationFailure() { return cancellationFailure },
    begin() {
      if (!active || !authority || pair?.stop.aborted || cancelling || cancellationFailure) return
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
export function bindPage(page: Pick<ReturnType<typeof accountPage>, 'clear'>, win: Window, doc: Document) {
  // Track independent causes across controller replacement. Showing the
  // document cannot acknowledge a history return, or vice versa.
  let hidden = doc.visibilityState !== 'visible'
  let away = false, frozen = false
  const readable = () => !hidden && !away && !frozen && doc.visibilityState === 'visible'
  const update = () => page.clear(readable() ? 'restore' : 'suspend')
  function visibility() {
    hidden = doc.visibilityState !== 'visible'
    update()
  }
  win.addEventListener('offline', () => page.clear('offline'))
  win.addEventListener('pagehide', () => { away = true; update() })
  win.addEventListener('pageshow', event => {
    if (!event.persisted) return
    away = false
    update()
  })
  doc.addEventListener('visibilitychange', visibility)
  doc.addEventListener('freeze', () => { frozen = true; update() })
  doc.addEventListener('resume', () => {
    if (!frozen) return
    frozen = false
    visibility()
  })
  if (hidden) update()
  return readable
}
