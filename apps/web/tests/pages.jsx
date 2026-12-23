// Offline S07 input generator and React markup observations. No browser, adapter,
// clocks, sessions or database outside this file participate in these tests.
import assert from 'node:assert/strict'
import {renderToStaticMarkup} from 'react-dom/server'
import {Status} from '../src/Status.tsx'
import {accountPage, bindPage} from '../src/page.ts'
import {observation, partial} from './account-cases.mjs'

const markup = state => renderToStaticMarkup(<Status state={state}/>)
const hidden = /Account values|960\.00|12\.34|900\.00|60\.00|4 shares|Partially filled|NEEDS_REVIEW|role="alert"/
let checks = 0

// Each source view is a supplied synthetic premise. This does not implement
// the source's persistence, competition or transaction protocol.
function scenario(warned = false) {
  // Both readers observe this synthetic source directly, independently
  // of the later per-page offline events.
  const stream = new AbortController()
  const source = {
    generation:'g', k:41, asOf:9, allowed:true, epoch:1,
    get ready() { return !stream.signal.aborted },
    set ready(value) { if (!value) stream.abort() },
    now:10, authEnd:100, snapshotEnd:200, maxAge:300, clearBound:1
  }
  function open(id, enabled = true) {
    const win = new EventTarget()
    const doc = Object.assign(new EventTarget(), {visibilityState:'visible'})
    let ticket, html, count = 0
    const issued = new WeakMap()
    const signal = AbortSignal.any([stream.signal])
    function verify() {
      const read = ticket = {...source}
      return response => {
        const proof = issued.get(response)
        issued.delete(response)
        if (!proof || proof.read !== read || proof.bytes !== JSON.stringify(response)) return
        const valid = () => source.ready && source.allowed && source.epoch === read.epoch
          && source.generation === read.generation && source.now >= proof.at
          && Number.isSafeInteger(source.clearBound) && source.clearBound >= 0
          && source.now + source.clearBound < Math.min(read.authEnd, source.authEnd,
            proof.expiry, proof.at + read.maxAge)
        return {valid, signal, clearBound:source.clearBound,
          deadline:Math.min(read.authEnd, source.authEnd, proof.expiry, proof.at + read.maxAge)}
      }
    }
    const authority = {
      startCheck:verify, now:() => source.now,
      coverage:() => ({epoch:source.epoch,signal}),
    }
    const page = accountPage(state => { html = markup(state); count++ }, enabled ? authority : undefined)
    bindPage(page, win, doc)
    function expect(step, visible = false, verdict = 'MATCH') {
      if (visible) {
        assert.match(html, /aria-label="Account values"/)
        assert.match(html, /4 shares/)
        assert.match(html, /Verified synthetic snapshot/)
        if (warned) assert.match(html, /role="alert"[^>]*>Hold reason · NEEDS_REVIEW/)
      } else assert.doesNotMatch(html, hidden)
      assert.equal((html.match(/<article/g) || []).length, 4)
      checks++
      console.log(JSON.stringify({id,step,render:count,expected:visible,values:hidden.test(html),warning:html.includes('NEEDS_REVIEW'),
        generation:source.generation,k:source.k,now:source.now,observation:'markup',verdict}))
    }
    // Only an explicit simulated confirmation can provide a bound delivery.
    // A successful confirmation survives lost delivery and cannot be borrowed.
    function confirm() {
      const read = ticket
      if (!read?.ready || !source.ready || !read.allowed || !source.allowed
          || source.epoch !== read.epoch || source.generation !== read.generation
          || read.k !== source.k || source.now <= source.asOf || source.now < read.now
          || !Number.isSafeInteger(source.clearBound) || source.clearBound < 0
          || source.now + source.clearBound >= Math.min(read.authEnd,source.authEnd,
            source.snapshotEnd, source.now + read.maxAge)) return
      source.k++
      source.asOf = source.now
      const response = warned ? observation('H2') : structuredClone(partial)
      issued.set(response, {read, bytes:JSON.stringify(response),
        at:source.now, expiry:source.snapshotEnd})
      return response
    }
    return {page, win, doc, confirm, expect}
  }
  return {source, open}
}

for (const name of ['A','B']) {
  const p = scenario().open(name,false)
  p.expect('sample initial')
  assert.equal(p.page.begin(),undefined)
  p.win.dispatchEvent(new Event('offline'))
  p.win.dispatchEvent(new Event('online'))
  p.expect('sample reconnect')
}

for (const warned of [false,true]) {
  const {source,open} = scenario(warned)
  const a = open('A'), b = open('B')
  a.expect('initial')
  b.expect('initial')
  const deliverA = a.page.begin(), lostB = b.page.begin()
  a.expect('pending')
  b.expect('pending')
  const response = a.confirm()
  assert.equal(source.k,42)
  a.expect('K42 committed, delivery pending')
  assert.equal(b.confirm(),undefined)
  lostB(response)
  b.expect('cannot borrow A42')
  deliverA(response)
  a.expect('own 42',true)
  source.now++
  const deliverB = b.page.begin()
  b.expect('independent new request')
  const fresh = b.confirm()
  assert.equal(source.k,43)
  deliverB(fresh)
  b.expect('own 43 without displaying 42',true)
  lostB(response)
  b.expect('late callback after 43',true)
  source.now++
  source.ready = false
  a.page.clear('offline')
  a.expect('gap A cleared')
  b.expect('gap B cleared before notice',false,'physical frames NOT RUN')
  source.now++
  b.page.clear('offline')
  b.expect('gap B cleared after notice',false,'BLOCKED if only this observation')
  for (const p of [a,b]) {
    p.page.begin()(partial)
    p.expect('replayed unproven 200')
    assert.equal(p.confirm(),undefined)
  }
}

{
  const {source,open} = scenario()
  const a = open('A')
  const late = a.page.begin(), response = a.confirm()
  a.win.dispatchEvent(new Event('pagehide'))
  assert.equal(a.page.begin(),undefined)
  a.expect('pagehide')
  a.win.dispatchEvent(Object.assign(new Event('pageshow'),{persisted:true}))
  a.expect('history restore')
  late(response)
  a.expect('pre-history callback')
  source.now++
  a.page.begin()(a.confirm())
  a.expect('fresh after restore',true)
  a.doc.visibilityState = 'hidden'
  a.doc.dispatchEvent(new Event('visibilitychange'))
  a.expect('hidden')
  a.doc.dispatchEvent(new Event('freeze'))
  a.doc.dispatchEvent(new Event('resume'))
  assert.equal(a.page.begin(),undefined)
  a.doc.visibilityState = 'visible'
  a.doc.dispatchEvent(new Event('visibilitychange'))
  a.expect('resume requires new read')
  const old = a.page.begin()
  source.now++
  const delivery = a.confirm()
  Object.assign(source,{generation:'h', k:0, asOf:source.now})
  a.page.clear('offline')
  a.expect('new anchor only')
  source.epoch++
  source.now++
  a.page.begin()(a.confirm())
  a.expect('new generation 1',true)
  old(delivery)
  a.expect('old generation callback',true)
  a.page.clear('revoke')
  a.expect('revoke clears all text')
}

for (const reason of ['revoked','replaced','expired','original expiry','snapshot','age','unknown bound','gap','tamper','403','503']) {
  const {source,open} = scenario()
  const p = open('B')
  if (reason === 'snapshot') source.snapshotEnd=90
  if (reason === 'age') source.maxAge=30
  const deliver = p.page.begin()
  const response = p.confirm()
  switch (reason) {
    case 'revoked': source.allowed=false; break
    case 'replaced': source.epoch++; break
    case 'expired': source.authEnd=source.now+1; break
    case 'original expiry': source.authEnd=200; source.now=99; break
    case 'snapshot': source.now=89; break
    case 'age': source.now=39; break
    case 'unknown bound': source.clearBound=undefined; break
    case 'gap': source.ready=false; break
    case 'tamper': response.body.cash.HKD='12.35'; break
    case '403': response.code=403; break
    case '503': response.code=503; break
  }
  deliver(response)
  p.expect('refuse '+reason)
}
for (const cause of ['missing coverage','no bound','no grant','at deadline']) {
  const {source,open} = scenario()
  const p = open('A')
  p.page.begin()
  if (cause === 'missing coverage') source.ready = false
  if (cause === 'no bound') source.clearBound = undefined
  if (cause === 'no grant') source.allowed = false
  if (cause === 'at deadline') source.snapshotEnd = source.now + source.clearBound
  assert.equal(p.confirm(), undefined)
  assert.equal(source.k,41)
  p.expect('no synthetic delivery: '+cause)
}
console.log('S07 markup checks',checks,'physical frames NOT RUN')
