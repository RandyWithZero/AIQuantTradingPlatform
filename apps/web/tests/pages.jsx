import {checkNavigation} from './navigation.jsx'
import {snapshot, cleared} from './screen.mjs'
import {messages} from './messages.mjs'
import {languagePreference} from '../src/locale.ts'
// Offline S07 input generator and React markup observations. No browser, adapter,
// clocks, sessions or database outside this file participate in these tests.
import assert from 'node:assert/strict'
import {renderToStaticMarkup} from 'react-dom/server'
import {Status} from '../src/Status.tsx'
import {accountPage, bindPage} from '../src/page.ts'
import {recoveryFixture} from './recovery-fixture.mjs'
import {partial, successes, failures, observation} from './account-cases.mjs'

const markup = (state, locale, beforeNavigate) => renderToStaticMarkup(
  <Status state={state} beforeNavigate={beforeNavigate} language={{preference:{locale},select:() => {}}}/>)
const hidden = /Account values|960\.00|12\.34|900\.00|60\.00|4 shares|Partially filled/
let checks = 0

// Each source view is a supplied synthetic premise. This does not implement
// the source's persistence, competition or transaction protocol.
function scenario() {
  const source = {
    generation:'g', k:41, asOf:9, ready:true, allowed:true, epoch:1,
    now:10, authEnd:100, snapshotEnd:200, maxAge:300, clearBound:1
  }
  function open(id, enabled = true) {
    const win = new EventTarget()
    const doc = Object.assign(new EventTarget(), {visibilityState:'visible'})
    let ticket, html, chinese, count = 0
    const issued = new WeakMap()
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
        return {valid, clearBound:source.clearBound,
          deadline:Math.min(read.authEnd, source.authEnd, proof.expiry, proof.at + read.maxAge)}
      }
    }
    const authority = {startCheck:verify, now:() => source.now}
    const page = accountPage(state => { html = markup(state, 'en'); chinese = markup(state, 'zh-CN'); count++ }, enabled ? authority : undefined)
    bindPage(page, win, doc)
    function expect(step, visible = false, verdict = 'MATCH') {
      if (visible) {
        assert.match(html, /aria-label="Account values"/)
        assert.match(html, /4 shares/)
        assert.match(html, /Verified synthetic snapshot/)
      } else assert.doesNotMatch(html, hidden)
      assert.equal((html.match(/<article/g) || []).length, 4)
      if (visible) {
        assert.match(chinese, /aria-label="账户数据"/)
        assert.match(chinese, /4 股/)
        assert.match(chinese, /合成快照已核验/)
      } else assert.doesNotMatch(chinese, /账户数据|960\.00|12\.34|900\.00|60\.00|4 股|部分成交/)
      assert.equal((chinese.match(/<article/g) || []).length, 4)
      checks++
      console.log(JSON.stringify({id,step,render:count,expected:visible,values:hidden.test(html),
        generation:source.generation,k:source.k,now:source.now,observation:'markup',languages:['en','zh-CN'],verdict}))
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
      const response = structuredClone(partial)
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

{
  const {source,open} = scenario()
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
  // Model a delayed notice. The page has not repainted. Do not report the
  // earlier markup as evidence of a timely clear or a physical frame.
  b.expect('gap B old markup retained before notice',true,'FAIL if visible at gap')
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

// Inspect the actual component in both languages even where the isolated
// browser cannot render a script. This is markup evidence only.
function checkCopy(state, locale) {
  const html = markup(state, locale)
  const copy = html.replace(/<button [^>]*lang="(?:en|zh-CN)".*?<\/button>/g,'')
    .replace(/aria-label="([^"]+)"/g,'>$1<').replace(/<[^>]*>/g,' ')
  assert.doesNotMatch(copy,/\{\w+\}|undefined|null/)
  if (locale === 'en') assert.doesNotMatch(copy,/\p{Script=Han}/u)
  else assert.doesNotMatch(copy.replace(
    /QuantLab|SIMULATOR \/ A|LOCAL_SIM|USD|HKD|SYNTH|HOLD|NEEDS_REVIEW|v1\.0\.0/g,''),/[a-zA-Z]/)
  return html
}

for (const locale of ['zh-CN','en']) {
  const en = locale === 'en'
  for (const id of successes) {
    const f = recoveryFixture()
    if (id === 'P2') f.session.role = 'AUDITOR'
    const finish = f.reader.begin()
    finish(f.attest(observation(id)))
    const html = checkCopy(f.reader.current(),locale)
    const fields = [...html.matchAll(/<dd>([^<]*)<\/dd>/g)].map(match => match[1])
    const body = observation(id).body
    assert.deepEqual(fields.slice(0,7),[
      body.cash.USD,body.cash.HKD ?? (en ? 'Not provided' : '未提供'),
      body.available_usd,body.reserved_usd,'SYNTH',body.position.qty+(en ? ' shares' : ' 股'),
      String(body.batch_count),
    ])
    assert.equal(html.includes('role="alert"'),id === 'H2')
    assert.equal(html.includes('NEEDS_REVIEW'),id === 'H2')
    assert.ok(html.includes(en ? 'FX time unknown · No combined valuation' : '汇率时点未知 · 无合并估值'))
    if (id === 'H2') assert.ok(html.includes(en ? 'Partially filled' : '部分成交'))
    console.log('markup',locale,id,'populated')
  }
  for (const id of failures) {
    for (const cache of [null,'no-store']) {
      const f = recoveryFixture()
      let html
      const page = accountPage(state => { html = checkCopy(state,locale) }, f.authority)
      const show = () => {
        f.clock.now++
        const finish = page.begin()
        finish(f.attest(observation('H2')))
        assert.match(html,/NEEDS_REVIEW/)
      }
      show()
      const late = page.begin()
      const pending = f.attest(observation('P1'))
      show()
      page.begin()({...observation(id),cache})
      const expected = id === 'H1' ? (en ? 'HOLD · Read failed' : 'HOLD · 读取失败') : (en ? 'Read denied' : '拒绝读取')
      for (let i=0; i<3; i++) {
        assert.ok(html.includes(expected))
        assert.doesNotMatch(html,/class="book"|role="alert"|NEEDS_REVIEW|SYNTH|\d+\.\d{2}\b|部分成交|Partially filled/)
        if (id !== 'H1') assert.doesNotMatch(html,/HOLD/)
        if (i < 2) late(pending)
      }
      console.log('markup',locale,id,cache,'cleared')
    }
  }
}

// Five independent P1 cases, seven deliveries per language. Keep language
// repaints outside the callback commit delta, as in the browser harness.
for (const initial of ['zh-CN','en']) {
  let attempts = 0
  for (const [kind,phase] of [
    ['foreground','active'], ['background','suspended'], ['history','suspended'],
    ['background','restored'], ['history','restored'],
  ]) {
    let locale = initial, html, commits = 0
    const f = recoveryFixture()
    const win = new EventTarget()
    const doc = Object.assign(new EventTarget(), {visibilityState:'visible'})
    const page = accountPage(state => {
      commits++
      html = checkCopy(state,locale)
    }, f.authority)
    bindPage(page,win,doc)
    const finish = page.begin()
    const receipt = f.attest(observation('P1'))
    function toggle() {
      locale = locale === 'en' ? 'zh-CN' : 'en'
      page.repaint()
      assert.doesNotMatch(html,/class="book"|role="alert"|960\.00/)
    }
    function deliver() {
      const before = commits
      finish(receipt)
      attempts++
      assert.equal(commits-before,kind === 'foreground' ? 1 : 0)
      if (kind === 'foreground') assert.match(html,/960\.00/)
      else assert.doesNotMatch(html,/class="book"|role="alert"|960\.00/)
      console.log('markup P1',initial,kind,phase,attempts,'commits',commits-before)
    }
    toggle()
    if (kind === 'foreground') {
      deliver()
      continue
    }
    if (kind === 'history') win.dispatchEvent(new Event('pagehide'))
    else {
      doc.visibilityState = 'hidden'
      doc.dispatchEvent(new Event('visibilitychange'))
    }
    toggle()
    if (phase === 'suspended') deliver()
    if (kind === 'history') win.dispatchEvent(Object.assign(new Event('pageshow'),{persisted:true}))
    else {
      doc.visibilityState = 'visible'
      doc.dispatchEvent(new Event('visibilitychange'))
    }
    toggle()
    if (phase === 'restored') {
      deliver()
      deliver()
    }
  }
  assert.equal(attempts,7)
}

// Project the real component's static markup into the same checks as the browser.
// Each sequence keeps its original reader. Only the language can change.
function project(html) {
  const text = fragment => fragment.replace(/<[^>]+>/g,'')
  const book = html.match(/<section aria-label="([^"]+)" class="book">(.*?)<\/section>/)
  return {
    status:text(html.match(/<p role="status"[^>]*>(.*?)<\/p>/)[1]),
    books:book ? [book[1]] : [],
    fields:[...(book?.[2] ?? '').matchAll(/<dt>([^<]+)<\/dt><dd>([^<]+)<\/dd>/g)]
      .map(([,label,value]) => [label,value]),
    alerts:[...html.matchAll(/<p role="alert"[^>]*>(.*?)<\/p>/g)].map(match => text(match[1])),
    text:text(html),
  }
}

for (const initial of ['zh-CN','en']) {
  const other = initial === 'en' ? 'zh-CN' : 'en'
  const t = messages(initial)
  const blank = checkCopy({label:'No snapshot'},initial)
  assert.ok(blank.includes('<nav aria-label="'+t('Page sections')+'">'))
  assert.equal((blank.match(/<button /g) ?? []).length,6)
  assert.equal((blank.match(/aria-current="location"/g) ?? []).length,1)
  assert.match(blank,/aria-expanded="false" aria-controls="sections"/)
  for (const [id,name] of [['account','Account snapshot'],['market','Market evidence'],['sources','Unconnected sources']]) {
    assert.match(blank,new RegExp('aria-controls="'+id+'"[^>]*><svg [^>]*aria-hidden="true".*?</svg>'+t(name)+'</button>'))
    assert.ok(blank.includes('id="'+id+'"'))
  }
  assert.doesNotMatch(blank,/<(a |form|input|select|textarea)|contenteditable/i)
  console.log('navigation',initial,'three section targets, empty sample')

  for (const id of [...successes,...failures]) {
    const ok = successes.includes(id)
    for (const cache of ok ? ['no-store'] : [null,'no-store']) {
      const f = recoveryFixture()
      if (id === 'P2') f.session.role = 'AUDITOR'
      let reads = 0, schedules = 0, html
      let stored = initial
      const pref = languagePreference(() => ({getItem:() => stored,setItem:(_,next) => { stored = next }}))
      const page = accountPage(state => { html = checkCopy(state,pref.locale) }, {
        ...f.authority,
        startCheck() { reads++; return f.authority.startCheck() },
        schedule() { schedules++; return () => {} },
      })
      const show = key => {
        const finish = page.begin()
        finish(f.attest(observation(key)))
      }
      if (ok) show(id)
      else {
        show('H2')
        snapshot('H2',initial,project(html))
        page.begin()({...observation(id),cache})
      }
      const label = id === 'H1' ? 'HOLD · Read failed' : 'Read denied'
      const stages = []
      for (const lang of [initial,other,initial]) {
        if (lang !== pref.locale) {
          pref.select(lang)
          page.repaint()
        }
        const view = project(html)
        const check = candidate => ok ? snapshot(id,lang,candidate) : cleared(id,lang,label,candidate)
        check(view)
        assert.equal(reads,ok ? 1 : 2)
        assert.equal(schedules,1)
        stages.push(view)
        if (lang !== other) continue
        function reject(reason,mutate) {
          const changed = structuredClone(view)
          mutate(changed)
          assert.throws(() => check(changed),assert.AssertionError,reason)
          console.log('rejected middle only',initial,other,id,cache,reason)
        }
        if (id === 'Z3') {
          reject('previous locale',v => { v.fields[1][1] = stages[0].fields[1][1] })
          reject('invented zero',v => { v.fields[1][1] = '0.00' })
        }
        if (id === 'Z1' || id === 'Z2') reject('lost zero',v => { v.fields[1][1] = messages(lang)('Not provided') })
        if (id === 'H2') {
          reject('dropped warning',v => { v.alerts = []; v.text = v.text.replace('NEEDS_REVIEW','') })
          reject('duplicate warning',v => { v.alerts.push(v.alerts[0]) })
          reject('lost partial',v => { v.fields[7][1] = messages(lang)('Filled') })
          reject('lost reserve',v => { v.fields[3][1] = '0.00' })
        }
        if (!ok) reject('retained text',v => { v.text += '960.00' })
        if (id === 'H3') reject('leaked HOLD',v => { v.text += 'HOLD' })
        if (id === 'H1') reject('wrong denial',v => { v.status = messages(lang)('Read denied') })
      }
      assert.deepEqual(stages[0],stages[2])
      console.log(JSON.stringify({id,cache,initial,other,readsAdded:0,rescheduled:0,
        stages:stages.map(v => [v.status,v.fields.map(pair => pair[1]),v.alerts])}))
    }
  }
}

checkNavigation(markup,project)
