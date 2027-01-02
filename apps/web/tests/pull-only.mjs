// Synthetic authority for S07 only. The v1 reader and sample never import it.
// Scope, session, clock and stream position here are independent test inputs.
// This models evidence checks, not an authentication or wire protocol.
import {readCycle} from '../src/status.ts'

const integer = n => Number.isSafeInteger(n) && n >= 0
function authorized(session, now) {
  return !!session && typeof session.subject === 'string' && !!session.subject.trim()
    && integer(session.epoch) && session.scope === 'SIMULATOR/A'
    && ['VIEWER','AUDITOR'].includes(session.role)
    && session.permission === 'account:read' && session.allowed === true
    && integer(now) && integer(session.expires) && now < session.expires
}

export function recoveryFixture(clock = {now: Date.parse('2026-01-05T14:30:00Z')}) {
  const session = {
    subject:'synthetic-viewer', epoch:1, scope:'SIMULATOR/A', role:'VIEWER',
    permission:'account:read', allowed:true, expires:clock.now+60000, clearBound:1,
  }
  // A known point on a single full-snapshot stream, never derived from batches.
  let last = {watermark:40, asOf:clock.now-1}
  const receipts = new WeakMap()
  let request

  const startCheck = () => {
    const started = clock.now
    const principal = structuredClone(session)
    const ticket = Symbol()
    request = ticket
    const current = () => authorized(principal, started) && authorized(session, clock.now)
      && clock.now < principal.expires
      && session.epoch === principal.epoch && session.subject === principal.subject
      && session.role === principal.role && started <= clock.now

    return response => {
      const receipt = receipts.get(response)
      receipts.delete(response)
      if (!receipt || receipt.ticket !== ticket || !current()
          || receipt.payload !== JSON.stringify(response)
          || receipt.subject !== principal.subject || receipt.epoch !== principal.epoch
          || receipt.scope !== principal.scope || response.read.role !== principal.role
          || receipt.source !== 'LOCAL_SIM' || receipt.stream !== 'ledger-A'
          || receipt.full !== true || receipt.previous !== last.watermark
          || !integer(receipt.watermark) || receipt.watermark !== last.watermark+1
          || !integer(receipt.asOf) || receipt.asOf <= last.asOf || receipt.asOf < started
          || !integer(receipt.expires)) return
      const valid = () => current() && receipt.asOf <= clock.now && clock.now < receipt.expires
      const deadline = Math.min(principal.expires, session.expires, receipt.expires)
      const {clearBound} = session
      if (!valid() || !integer(clearBound) || clock.now+clearBound >= deadline) return
      last = {watermark:receipt.watermark, asOf:receipt.asOf}
      return {valid, deadline, clearBound}
    }
  }

  // Called only by the test producer, after begin(). Object identity plus
  // frozen bytes prevent substitution of an identical clone or a changed body.
  function attest(response, patch={}) {
    receipts.set(response, Object.freeze({
      ticket:request, subject:session.subject, epoch:session.epoch, scope:session.scope,
      source:'LOCAL_SIM', stream:'ledger-A', full:true, payload:JSON.stringify(response),
      asOf:clock.now, expires:clock.now+1000,
      previous:last.watermark, watermark:last.watermark+1, ...patch,
    }))
    return response
  }
  const reader = readCycle(() => {
    const check = startCheck()
    return response => check(response)?.valid
  })
  return {reader, authority:{startCheck, now:() => clock.now}, session, clock, attest}
}
