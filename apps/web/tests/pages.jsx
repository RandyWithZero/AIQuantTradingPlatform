import {checkCombination} from './combination.jsx'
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

const markup = (state, locale, beforeNavigate, unavailable=false) => renderToStaticMarkup(
  <Status state={state} beforeNavigate={beforeNavigate} language={{preference:{locale,unavailable},select:() => {}}}/>)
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
    let ticket, html, chinese, count = 0
    const issued = new WeakMap()
    const signal = AbortSignal.any([stream.signal])
    const bindings = new WeakMap(), verified = [], starts = []
    let shown
    function verify(coverage) {
      starts.push(coverage.signal===signal && coverage.epoch===source.epoch)
      const read = ticket = {...source,request:starts.length}
      return response => {
        const proof = issued.get(response)
        const deleted = issued.delete(response)
        verified.push([!!proof,deleted,issued.has(response)])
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
      localCoverage:() => ({epoch:source.epoch,signal}),
    }
    const page = accountPage((state, guard, origin) => {
      html = markup(state, 'en', guard)
      chinese = markup(state, 'zh-CN', guard)
      shown = state.snapshot ? bindings.get(origin)?.k ?? 'UNKNOWN' : undefined
      count++
    }, enabled ? authority : undefined)
    bindPage(page, win, doc)
    function expect(step, visible = false, verdict = 'MATCH') {
      for (const [lang,output] of [['en',html],['zh-CN',chinese]]) {
        const view = project(output)
        if (visible) snapshot(warned ? 'H2' : 'P1', lang, view)
        else {
          assert.deepEqual([view.books, view.fields, view.alerts],[[],[],[]])
          assert.doesNotMatch(view.text,/SYNTH|NEEDS_REVIEW|Hold reason|暂挂原因|部分成交|Partially filled|\d+\.\d{2}|\d+ (股|shares)|Booking batches|入账批次/)
        }
        assert.equal((output.match(/<article/g) || []).length, 4)
        console.log(JSON.stringify({id,step,language:lang,render:count,expected:visible,
          values:!!view.books.length,warning:!!view.alerts.length,shown:shown ?? null,
          generation:source.generation,k:source.k,now:source.now,observation:'markup',verdict}))
      }
      checks++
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
      bindings.set(response,{page:id,k:source.k,request:read.request,epoch:read.epoch})
      issued.set(response, {read, bytes:JSON.stringify(response),
        k:source.k, at:source.now, expiry:source.snapshotEnd})
      return response
    }
    function deliver(step,complete,body,expected,expectedK) {
      const before=[starts.length,verified.length,count]
      const present=issued.has(body)
      complete(body)
      const delta=[starts.length-before[0],verified.length-before[1],count-before[2]]
      const actions=verified.slice(before[1])
      console.log('R03',{step,id,request:starts.length,binding:bindings.get(body)??null,delta,
        present,actions,remaining:issued.has(body),shown:shown??null,sourceK:source.k})
      assert.ok(starts.every(Boolean))
      assert.deepEqual(delta,[0,Number(expected!=='late'),Number(expected!=='late')])
      assert.deepEqual(actions,expected==='late'?[]:[[expected==='own',expected==='own',false]])
      assert.equal(present,expected==='own')
      assert.equal(issued.has(body),false)
      assert.equal(shown,expectedK)
    }
    return {page, win, doc, confirm, expect, deliver, has:body=>issued.has(body),
      get shown(){return shown}, get commits(){return count}}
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
  const beforeBorrow = () => [source.k,a.shown,b.shown,a.has(response),b.has(response)]
  assert.deepEqual(beforeBorrow(),[42,undefined,undefined,true,false])
  b.deliver('borrow',lostB,response,'foreign',undefined)
  assert.deepEqual(beforeBorrow(),[42,undefined,undefined,true,false])
  b.expect('cannot borrow A42')
  a.deliver('own 42',deliverA,response,'own',42)
  a.expect('own 42',true)
  source.now++
  const deliverB = b.page.begin()
  b.expect('independent new request')
  const fresh = b.confirm()
  assert.equal(source.k,43)
  b.deliver('own 43',deliverB,fresh,'own',43)
  b.expect('own 43 without displaying 42',true)
  const commits = b.commits
  b.deliver('old callback',lostB,response,'late',43)
  assert.deepEqual([a.shown,b.shown,source.k,b.commits],[42,43,43,commits])
  a.expect('still own 42',true)
  b.expect('late callback after 43',true)
  source.now++
  source.ready = false
  assert.deepEqual([a.shown,b.shown,source.k],[undefined,undefined,43])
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
for (const pageId of ['A','B']) for (const initial of ['zh-CN','en']) {
  let attempts = 0
  for (const [kind,phase] of [
    ['foreground','active'], ['background','suspended'], ['history','suspended'],
    ['background','restored'], ['history','restored'],
  ]) {
    let locale = initial, html, commits = 0, binding, suspended = false
    const f = recoveryFixture()
    const win = new EventTarget()
    const doc = Object.assign(new EventTarget(), {visibilityState:'visible'})
    const page = accountPage((state,guard,origin) => {
      binding=f.binding(state,origin)
      commits++
      html = checkCopy(state,locale)
    }, f.authority)
    bindPage(page,win,doc)
    const original = page.begin()
    const finish = new Proxy(original,{apply(target,receiver,args){
      f.calls.deliveries++
      return Reflect.apply(target,receiver,args)
    }})
    const receipt = f.attest(observation('P1'))
    function toggle() {
      locale = locale === 'en' ? 'zh-CN' : 'en'
      page.repaint()
      cleared('P03',locale,suspended?'Stale · Read interrupted':'Awaiting snapshot',project(html))
      assert.equal(binding,null)
    }
    function deliver() {
      const before = commits, prior = f.calls.deliveries
      const checksBefore=f.calls.checks, deletions=f.calls.deletes.length
      assert.ok(f.has(receipt))
      finish(receipt)
      attempts++
      const accepted = kind==='foreground'
      assert.deepEqual([f.calls.starts,f.calls.deliveries-prior,f.calls.checks,f.has(receipt),f.watermark()],
        [1,1,Number(accepted),!accepted,accepted?41:40])
      assert.deepEqual(f.calls.deletes,accepted?[true]:[])
      assert.equal(commits-before,kind === 'foreground' ? 1 : 0)
      assert.equal(binding,accepted?f.ticket(receipt):null)
      if (accepted) snapshot('P1',locale,project(html))
      else cleared('P03',locale,'Stale · Read interrupted',project(html))
      console.log('P03',{pageId,initial,locale,kind,phase,attempts,ticket:f.ticket(receipt),
        starts:prior===0?f.calls.starts:0,deliveries:f.calls.deliveries-prior,
        checks:f.calls.checks-checksBefore,deletes:f.calls.deletes.slice(deletions),
        before:true,remaining:f.has(receipt),verified:f.watermark(),binding,commits:commits-before})
    }
    toggle()
    if (kind === 'foreground') {
      deliver()
      continue
    }
    suspended=true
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
      let reads = 0, schedules = 0, commits = 0, html, late, receipt
      const peer=recoveryFixture({now:10})
      let peerView,peerCommits=0
      const otherPage=accountPage(state=>{
        peerCommits++
        peerView=project(checkCopy(state,other))
      },{...peer.authority,schedule:()=>()=>{}})
      otherPage.begin()(peer.attest(observation('H2')))
      snapshot('H2',other,peerView)
      const stable=()=>{
        assert.deepEqual([peerCommits,peer.watermark(),peer.calls.starts],[3,41,1])
        snapshot('H2',other,peerView)
      }
      let stored = initial
      const pref = languagePreference(() => ({getItem:() => stored,setItem:(_,next) => { stored = next }}))
      const page = accountPage(state => { commits++; html = checkCopy(state,pref.locale) }, {
        ...f.authority,
        startCheck(proof) { reads++; return f.authority.startCheck(proof) },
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
        const original = page.begin()
        late = body => { original(body); f.calls.deliveries++ }
        receipt = f.attest(observation('P1'))
        f.clock.now++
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
        stable()
        assert.equal(f.watermark(),ok ? 41 : 42)
        assert.equal(reads,ok ? 1 : 4)
        assert.equal(schedules,ok ? 1 : 2)
        if (!ok && stages.length) {
          const k = f.watermark()
          for (let n=1;n<=2;n++) {
            const prior = [commits,f.calls.deliveries]
            late(receipt)
            assert.deepEqual([commits,f.calls.deliveries,f.watermark()],[prior[0],prior[1]+1,k])
            check(project(html))
            stable()
          }
        }
        stages.push(view)
        if (lang !== other) continue
        function reject(reason,mutate) {
          const changed = structuredClone(view)
          mutate(changed)
          assert.throws(() => check(changed),assert.AssertionError,reason)
          console.log('rejected middle only',initial,other,id,cache,reason)
        }
        if (ok) {
          reject('wrong unit',v=>{ v.fields[5][1] = v.fields[5][1].split(' ')[0]+' lots' })
          reject('stale label',v=>{ v.fields[0][0] = stages[0].fields[0][0] })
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
checkCombination(markup,project)

// Neither the resource inventory nor six identical Unknown values verify
// where a translation was rendered.
for (const initial of ['zh-CN','en']) {
  const other = initial === 'en' ? 'zh-CN' : 'en'
  const t = messages(initial)
  const blank = checkCopy({label:'No snapshot'},initial)
  const signals = blank.match(/<dl class="signals">(.*?)<\/dl>/)[1]
  assert.deepEqual([...signals.matchAll(/<dt>([^<]*)<\/dt><dd>([^<]*)<\/dd>/g)]
    .map(([,name,value])=>[name,value]).sort(),
    ['Broker link','Risk usage','Kill switch','Last reconciliation','Order timeline','Authorization expiry']
      .map(key=>[t(key),t('Unknown')]).sort())
  assert.ok(blank.includes('<span>'+t('LOCAL_SIM · Synthetic sample')+'</span>'))
  assert.ok(blank.includes('<footer>'+t('Offline sample · v1.0.0 · Live trading and options disabled')+'</footer>'))

  // A successful write may still fail its first read-back. A later verified
  // write must remove the warning in both languages.
  let stored = initial, failRead = false
  const pref = languagePreference(()=>({
    getItem() { if (failRead) throw Error('read-back'); return stored },
    setItem(_,value) { stored = value },
  }))
  for (const lang of [other,initial]) {
    failRead = lang === other
    pref.select(lang)
    assert.deepEqual([stored,pref.locale,pref.unavailable],[lang,lang,failRead])
    const html = markup({label:'No snapshot'},pref.locale,()=>{},pref.unavailable)
    const header = html.match(/<header>(.*?)<\/header>/)[1]
    assert.deepEqual([...header.matchAll(/<small>([^<]*)<\/small>/g)].map(m=>m[1]),
      failRead ? [messages(lang)('Language preference cannot be saved')] : [])
  }

  // Additional valid currency and holds, outside the frozen GET captures.
  const hold503 = {...partial,code:503,body:{detail:'HOLD'}}
  for (const [hold,error,label] of [
    [null,null,'Invalid snapshot'],
    ['ALIAS_CONFLICT',{...hold503,read:undefined},'Read denied'],
    ['EXECUTION_CONFLICT',{...hold503,source:'OTHER'},'Invalid source or scope'],
    ['LIMIT_EXCEEDED',{...hold503,body:null},'Read failed'],
    ['CORRECTION_CONFLICT',{...hold503,body:{detail:'OTHER'}},'Read failed'],
    ['UNKNOWN_EXECUTION',{...partial,cache:null},'Invalid snapshot'],
    ['RECONCILE_REQUIRED',{...hold503,path:partial.path+'/audit'},'Invalid source or scope'],
  ]) {
    const f = recoveryFixture({now:10})
    let view, binding, lang = initial, commits = 0, arms = 0
    const page = accountPage((state,guard,origin)=>{
      view = project(markup(state,lang,guard))
      binding = f.binding(state,origin)
      commits++
    },{...f.authority,schedule() { arms++; return ()=>{} }})
    const late = page.begin()
    const pending = f.attest(observation('P1'))
    const input = observation('P1')
    input.body.hold = hold
    input.body.cash.EUR = '87.60'
    page.begin()(f.attest(input))
    for (const next of [initial,other,initial]) {
      if (next !== lang) { lang = next; page.repaint() }
      const copy = messages(lang)
      const reason = copy('Hold reason · {reason}').replace('{reason}',hold ?? copy('None reported'))
      assert.equal(binding,f.ticket(input))
      assert.equal(view.status,copy('Verified synthetic snapshot'))
      assert.deepEqual(view.fields.filter(([key])=>key.startsWith('EUR')),
        [[copy('{currency} cash').replace('{currency}','EUR'),'87.60']])
      assert.deepEqual(view.alerts,hold ? [reason] : [])
      assert.equal(view.text.split(reason).length,2)
      assert.ok(view.text.includes(copy('FX time unknown · No combined valuation · SYNTH has no market assignment')))
    }
    function empty(expected) {
      cleared(hold ?? 'no hold',lang,expected,view)
      assert.equal(binding,null)
      assert.doesNotMatch(view.text,/EUR|None reported|未报告/)
      if (hold) assert.ok(!view.text.includes(hold))
    }
    const finish = page.begin()
    empty('Awaiting snapshot')
    finish(error)
    empty(label)
    for (const next of [other,initial]) {
      lang = next
      page.repaint()
      empty(label)
      const before = commits
      late(pending)
      assert.equal(commits,before)
      empty(label)
      assert.deepEqual([f.calls.starts,f.calls.checks,f.watermark(),arms],[3,1,41,1])
    }
  }
}
