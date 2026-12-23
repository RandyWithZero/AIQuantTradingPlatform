import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {accountPage, bindPage} from '../src/page.ts'
import {quoteAge, expiry} from '../src/status.ts'
import {observation} from './account-cases.mjs'
import {recoveryFixture} from './recovery-fixture.mjs'
import {classify, markets, checkRows} from './s07-evidence.mjs'

// Actual page controllers. Separate synthetic verifiers and request tickets.
// The last commit is inspected without reading the controller again.
function open(clock) {
  const f = recoveryFixture(clock)
  const win = new EventTarget()
  const doc = Object.assign(new EventTarget(),{visibilityState:'visible'})
  let last, fire, due
  const page = accountPage(state => { last = state }, {
    ...f.authority, schedule(delay,expire) {
      due = clock.now+delay
      fire = expire
      return () => { fire = undefined }
    },
  })
  bindPage(page,win,doc)
  const empty = () => assert.equal(last.snapshot,undefined)
  const h2 = () => assert.deepEqual(last.snapshot,observation('H2').body)
  function read(patch={}) {
    const deliver = page.begin()
    const response = f.attest(observation('H2'),patch)
    deliver(response)
    return response
  }
  empty()
  return {page,win,doc,f,empty,h2,read,get last(){return last},get timer(){return {due,fire}}}
}

// Inspect the last commit on each page, never a pull that might refresh it.
function inspect(pages, reason, first, step) {
  const pair = {}
  for (const [page,p] of Object.entries(pages)) {
    const {snapshot} = p.last
    pair[page] = {values:snapshot !== undefined, warning:snapshot?.hold === 'NEEDS_REVIEW'}
    console.log('S07',JSON.stringify({reason,first,step,page,...pair[page],
      cash:snapshot?.cash ?? null,hold:snapshot?.hold ?? null}))
  }
  return pair
}

function assertPairEmpty(pages, observed) {
  const blank = {values:false,warning:false}
  assert.deepEqual(observed,{A:blank,B:blank})
  pages.A.empty()
  pages.B.empty()
}

for (const reason of ['offline','revoke']) for (const first of ['A','B']) {
  test('S07 pre-notice clear · '+reason+' first '+first,()=>{
    const clock = {now:10}
    const pages = {A:open(clock),B:open(clock)}
    const early = pages[first], late = pages[first==='A'?'B':'A']
    for (const p of [early,late]) { p.read(); p.h2() }
    const record = step => inspect(pages,reason,first,step)
    record('positive')
    clock.now++
    for (const p of [early,late]) p.f.session.allowed = false
    early.page.clear(reason)
    early.empty()
    assertPairEmpty(pages,record('before late notice'))
    clock.now++
    late.page.clear(reason)
    assertPairEmpty(pages,record('after late notice'))
    for (const p of [early,late]) {
      const other = p===early ? late : early
      Object.assign(p.f.session,{allowed:true,epoch:2})
      p.empty()
      p.page.begin()(other.f.attest(observation('H2')))
      p.empty()
      for (const patch of [{subject:'other'},{scope:'SIMULATOR/B'},{epoch:1},
        {previous:40},{watermark:43},{full:false}]) { p.read(patch); p.empty() }
      p.read({previous:41,watermark:42})
      p.h2()
    }
    record('recovered')
  })
}

for (const kind of ['auth','snapshot']) test('S07 armed cutoff · '+kind,()=>{
  const clock = {now:10}
  const pages = [open(clock),open(clock)]
  for (const p of pages) {
    p.f.session.clearBound = undefined
    p.read()
    p.empty()
    p.f.session.epoch++ // earlier bound change aborted the old signal
    p.f.session.clearBound = 2
    if (kind==='auth') p.f.session.expires = 20
    p.read({expires:kind==='auth'?30:20})
    p.h2()
    assert.equal(p.timer.due,18)
  }
  clock.now = 18
  for (const p of pages) { p.timer.fire(); p.empty() }
})

for (const path of ['background','bfcache-hit','bfcache-miss','reload','offline-reopen']) {
  for (const source of ['memory','disk','miss']) test('S07 model · '+path+' / '+source,()=>{
    const clock = {now:10}
    const pages = [open(clock),open(clock)]
    const previous = pages.map(p=>p.read())
    for (const p of pages) p.h2()
    clock.now++
    for (const [i,p] of pages.entries()) {
      const late = p.timer.fire
      if (path==='background') {
        p.doc.visibilityState = 'hidden'
        p.doc.dispatchEvent(new Event('visibilitychange'))
        p.doc.dispatchEvent(new Event('freeze'))
      } else p.win.dispatchEvent(new Event('pagehide'))
      p.empty()
      assert.equal(p.page.begin(),undefined)
      let q = p
      if (path==='background') {
        p.doc.visibilityState = 'visible'
        p.doc.dispatchEvent(new Event('resume'))
      } else if (path==='bfcache-hit') {
        p.win.dispatchEvent(Object.assign(new Event('pageshow'),{persisted:true}))
      } else q = open(clock)
      q.empty()
      const old = q.page.begin()
      const body = q.f.attest(observation('H2'))
      q.page.clear('revoke')
      q.f.session.allowed = false
      old(body)
      q.empty()
      if (source!=='miss') {
        const cached = previous[i]
        q.page.begin()(source==='memory' ? cached : JSON.parse(JSON.stringify(cached)))
        q.empty()
      }
      q.page.begin()(observation('H1'))
      q.empty()
      if (path==='offline-reopen') q.win.dispatchEvent(new Event('offline'))
      Object.assign(q.f.session,{epoch:2,allowed:true})
      q.empty()
      for (const field of ['subject','scope']) {
        const initial = q.f.session[field]
        const finish = q.page.begin()
        const pending = q.f.attest(observation('H2'))
        q.f.session[field] = 'other'
        finish(pending)
        q.empty()
        q.f.session[field] = initial
        q.f.session.epoch++ // loss during the pending read closed this epoch
      }
      q.page.begin()(body)
      q.empty()
      q.page.begin()(observation('H2'))
      q.empty()
      q.read()
      late()
      q.h2()
    }
  })
}

// Independent shared-source sequence. B never displays A's 42. A new epoch
// uses 43 -> 44 on A and 44 -> 45 on B. All numbers are synthetic.
function timeline(page) {
  const k = page==='A' ? 42 : 43
  const doc = page+'1', restoredDoc = page+'2'
  const grant = {page,doc:restoredDoc,request:page+'-new',subject:'viewer',session:'s',
    scope:'SIMULATOR/A',allowed:true,epoch:2,full:true,stream:'ledger-A',
    previous:k+1,k:k+2,at:16+Number(page==='B'),expires:30}
  const frame = (seq,start,end,extra={}) => ({page,doc,seq,start,end,visible:true,
    values:false,warning:false,...extra})
  return {clock:'shared',error:0,restoredDoc,grant,frames:[
    frame(0,0,1),
    frame(1,1,9,{values:true,warning:true,k,request:page+'-old'}),
    frame(2,9,12),
    frame(3,12,15,{visible:false}),
    frame(4,15,18,{doc:restoredDoc}),
    frame(5,18,21,{doc:restoredDoc,values:true,warning:true,k:grant.k,request:grant.request}),
  ]}
}
const config = {cut:10,planned:true,restore:15,stop:21,bound:true}
// Independently specify the target page's first diagnostic and original frame sequence.
const firstHit = {
  'first frame':['first',0], 'first warning':['first',0], 'hidden then first visible':['first',1],
  'gap value alone':['gap',2], 'gap warning alone':['gap',2],
  'gap old pixels without repaint':['gap',1], 'deadline equality':['planned-cut',1],
  'restore flash':['restore-first',4], 'restore old alert':['restore-first',4],
  'other session':['session',5], 'wrong request':['request',5], 'wrong predecessor':['previous',5],
  'expired proof':['expired',5], 'expiry at end':['expiry-equal',5],
  'missing recovery':['missing-recovery',5], 'missing proof':['missing-grant',5],
  'missing page':['missing-page',null], 'clock uncertainty':['clock',null],
  'empty screenshot only':['interval',4], 'lost interval':['interval',3],
  'handoff hidden blank':['restore-first',6], 'handoff missing interval':['interval',5],
  'handoff missing sequence':['sequence',null], 'handoff no target identity':['missing-target',null],
  'handoff unidentified blank':['doc-id',5], 'handoff wrong page blank':['page-id',5],
  'handoff incomplete blank':['fields',5],
}
function example(name,expected,mutate,settings={}) {
  test('S07 synthetic '+expected+' · '+name,()=>{
    const pair = {A:timeline('A'),B:timeline('B')}
    const before = structuredClone(pair)
    if (settings.bound === false) {
      for (const p of Object.values(before)) for (const f of p.frames) f.values = f.warning = false
    }
    const missingHandoff = name.includes('handoff') && expected === 'BLOCKED'
    if (missingHandoff) {
      const target = name.split(' ')[0]
      const f = before[target].frames
      f[3].end = 14
      Object.assign(f[4],{start:14,doc:target+'1'})
      f[5].start = 19
      f[5].seq = 6
      f.splice(5,0,{...f[4],seq:5,start:18,end:19,doc:target+'2'})
    }
    assert.equal(classify(before,{...config,...settings}),'MATCH')
    mutate(pair)
    const id = name.split(' ')[0]
    if (id === 'A' || id === 'B') {
      const peer = id === 'A' ? 'B' : 'A'
      assert.deepEqual(pair[peer],before[peer])
      console.log(JSON.stringify({id,reason:name,expected,before:before[id],after:pair[id] ?? null}))
    }
    const hits=[]
    const actual = classify(pair,{...config,...settings},hits)
    console.log(JSON.stringify({name,actual,hits}))
    if (expected==='MATCH') assert.deepEqual(hits,[])
    else {
      const key=name.slice(2)
      const hit=firstHit[key] ?? (key.startsWith('no bound ')?['unbounded',1]:['restore-first',5])
      assert.deepEqual(hits.map(h=>[h.page,h.reason,h.seq]),[[id,...hit]])
    }
    if (name.includes('handoff')) console.log('handoff-result',name,expected,actual)
    assert.equal(actual,expected)
  })
}
example('continuous control','MATCH',()=>{})
example('no bound, both hidden','MATCH',pair=>{
  for (const p of Object.values(pair)) for (const f of p.frames) f.values = f.warning = false
},{bound:false})
for (const id of ['A','B']) {
  const check = (name,expected,change,settings) =>
    example(id+' '+name,expected,pair=>change(pair[id].frames,pair[id],pair),settings)
  // F5 starts from two entirely empty pages, never a populated peer.
  for (const [values,warning] of [[true,false],[false,true],[true,true]]) {
    example(id+' no bound '+values+'/'+warning, 'FAIL', pair=>{
      for (const p of Object.values(pair)) for (const f of p.frames) f.values = f.warning = false
      Object.assign(pair[id].frames[1],{values,warning})
    },{bound:false})
  }
  check('first frame','FAIL',f=>{f[0].values=true})
  check('first warning','FAIL',f=>{f[0].warning=true})
  check('unplanned control','MATCH',()=>{},{planned:false})
  check('gap value alone','FAIL',f=>{f[2].values=true},{planned:false})
  check('hidden then first visible','FAIL',f=>{f[0].visible=false})
  check('deadline equality','FAIL',f=>{f[1].end=f[2].start=10})
  check('gap old pixels without repaint','FAIL',f=>{f[1].end=f[2].start=11},{planned:false})
  check('gap warning alone','FAIL',f=>{f[2].warning=true},{planned:false})
  check('restore flash','FAIL',f=>{f[4].values=true})
  check('restore old alert','FAIL',f=>{f[4].warning=true})
  check('other session','FAIL',(_,p)=>{p.grant.session='old'})
  check('wrong request','FAIL',f=>{f[5].request='stale'})
  check('wrong predecessor','FAIL',(_,p)=>{p.grant.previous--})
  check('expired proof','FAIL',(_,p)=>{p.grant.expires=18})
  check('expiry at end','FAIL',(_,p)=>{p.grant.expires=21})
  check('missing recovery','BLOCKED',f=>{f[5].values=f[5].warning=false})
  check('missing proof','BLOCKED',(_,p)=>{delete p.grant})
  check('missing page','BLOCKED',(_,p,pair)=>{delete pair[id]})
  check('empty screenshot only','BLOCKED',(_,p)=>{p.frames=[p.frames[4]]})
  check('lost interval','BLOCKED',f=>{f.splice(2,1)})
  check('clock uncertainty','BLOCKED',(_,p)=>{p.error=1})

  // An old, empty document straddles restore=15. Even with a valid grant
  // at 16 (A) or 17 (B), the new document must first display an empty frame.
  function handoff(name,expected,edit=()=>{}) {
    check('handoff '+name,expected,(f,p)=>{
      f[3].end = 14
      Object.assign(f[4],{start:14,doc:id+'1'})
      edit(f,p)
    })
  }
  function insertBlank(f) {
    f[5].start = 19
    f[5].seq = 6
    f.splice(5,0,{...f[4],seq:5,start:18,end:19,doc:id+'2'})
  }
  handoff('H2','FAIL')
  handoff('empty then H2','MATCH',insertBlank)
  handoff('values only','FAIL',f=>{f[5].warning=false})
  handoff('warning only','FAIL',f=>{f[5].values=false})
  handoff('hidden blank','FAIL',f=>{insertBlank(f); f[5].visible=false})
  handoff('first value only','FAIL',f=>{insertBlank(f); f[5].values=true})
  handoff('first warning only','FAIL',f=>{insertBlank(f); f[5].warning=true})
  handoff('missing interval','BLOCKED',f=>{insertBlank(f); f[4].end=17})
  handoff('missing sequence','BLOCKED',f=>{insertBlank(f); delete f[5].seq})
  handoff('no target identity','BLOCKED',(f,p)=>{insertBlank(f); delete p.restoredDoc})
  handoff('unidentified blank','BLOCKED',f=>{insertBlank(f); delete f[5].doc})
  handoff('wrong page blank','BLOCKED',f=>{insertBlank(f); f[5].page=id==='A'?'B':'A'})
  handoff('incomplete blank','BLOCKED',f=>{insertBlank(f); delete f[5].warning})
}

// Only declared rows and time functions exist in v1. SYNTH has no market.
const component = readFileSync(new URL('../src/Status.tsx',import.meta.url),'utf8')
for (const row of markets) test('S07 declaration and quote clock · '+row[0],()=>{
  const declared = [...component.matchAll(/\['([^']+)',\s*'([^']+)',\s*'([^']+)',\s*'([^']+)'\]/g)]
    .map(([,name,currency,unit,feature])=>[name,currency+' · '+unit,feature])
  assert.equal(declared.length,4)
  assert.deepEqual(declared[markets.indexOf(row)],row)
  // The localized, rendered rows (including units and status) are inspected in pages.jsx.
  assert.ok(component.includes('SYNTH has no market assignment'))
  assert.deepEqual([1,0,5001,undefined].map(t=>quoteAge(5000,t)),
    ['Within window','Expired','Future timestamp','Missing'])
  if (row[2]==='Disabled') {
    // ADR 0003 synthetic 2026-03-20 16:00 local. This is only a clock test.
    const end = Date.parse(row[0]==='US options'?'2026-03-20T20:00Z':'2026-03-20T08:00Z')
    assert.deepEqual([-1,0,1].map(d=>expiry(end+d,end)),['Before expiry','Expired','Expired'])
  }
  for (const visible of [true,false]) {
    const obs = [0,1].map(()=>({
      values:Number(visible),alerts:visible?['Hold reason · NEEDS_REVIEW']:[],
      text:visible?'960.00 12.34 900.00 60.00 4 shares Partially filled':'',
      rows:markets.map(([name,unit,feature])=>[name,unit,'Missing','Not run',feature]),
    }))
    const label = visible?'H2':'empty'
    const expected = {A:label,B:label}
    checkRows(obs,expected)
    const target = obs[1].rows[markets.indexOf(row)]
    for (const [column,bad] of [[0,'SYNTH'],[1,'lots'],[2,'Expired'],[3,'Pass'],[4,'Enabled']]) {
      const prior = target[column]
      target[column] = bad
      assert.throws(()=>checkRows(obs,expected),assert.AssertionError)
      target[column] = prior
    }
  }
})

// Offline ADR 0003 reference vectors, not positions inferred from SYNTH.
test('S07 synthetic unit counterexamples',()=>{
  const shares = (lots,size,quantity)=>assert.equal(quantity,lots*size)
  shares(2,1,2)
  shares(2,100,200)
  assert.throws(()=>shares(2,100,2),assert.AssertionError)
  for (const [id,multiplier,deliverable,expected] of [
    ['US-P',37,75,[111,225]],['HK-P',40,60,[120,180]],
  ]) {
    const check = (m,d)=>assert.deepEqual([3*m,3*d],expected,id)
    check(multiplier,deliverable)
    assert.throws(()=>check(deliverable,multiplier),assert.AssertionError)
  }
})

test('S07 pull-only authority cannot publish even one H2 commit',()=>{
  for (const coverage of [undefined, () => undefined, () => { throw new Error('unavailable') },
    () => ({epoch:1,signal:AbortSignal.abort()}), () => ({epoch:NaN,signal:new AbortController().signal})]) {
    const f = recoveryFixture({now:10})
    const frames = []
    const page = accountPage(state=>frames.push(state),{...f.authority,coverage})
    const finish = page.begin()
    finish(f.attest(observation('H2')))
    assert.ok(frames.length >= 2)
    assert.ok(frames.every(state=>state.snapshot === undefined))
  }
})

test('S07 loss is local even before either page receives an offline event',()=>{
  const clock = {now:10}
  const a = open(clock), b = open(clock)
  for (const p of [a,b]) { p.read(); p.h2() }
  const stale = a.timer.fire
  a.f.session.allowed = false
  a.empty()
  b.h2()
  assert.equal(a.timer.fire,undefined)
  clock.now++
  a.f.session.allowed = true
  a.read()
  a.empty()
  a.f.session.epoch++
  a.empty()
  a.read({previous:41,watermark:42})
  stale()
  a.h2()
  b.h2()
})

for (const reason of ['offline','revoke']) test('S07 '+reason+' requires a newer local grant',()=>{
  const p = open({now:10})
  p.read()
  p.h2()
  p.page.clear(reason)
  p.f.clock.now++
  p.read()
  p.empty()
  p.f.session.epoch++
  p.empty()
  p.read({previous:41,watermark:42})
  p.h2()
})

test('S07 loss during delivery invalidates the ticket without advancing K',()=>{
  const p = open({now:10})
  const deliver = p.page.begin()
  const old = p.f.attest(observation('H2'))
  p.f.session.allowed = false
  p.f.session.allowed = true
  deliver(old)
  p.empty()
  p.read()
  p.empty()
  p.f.session.epoch++
  p.read({previous:40,watermark:41})
  p.h2()
})

test('S07 a later session expiry cannot postpone the armed cutoff',()=>{
  const p = open({now:10})
  p.f.session.expires = 20
  p.read()
  p.h2()
  p.f.session.expires = 100
  assert.equal(p.timer.due,19)
  p.f.clock.now = 19
  p.timer.fire()
  p.empty()
})

test('S07 a peer signal cannot cover a locally attested read',()=>{
  const clock = {now:10}
  const a = recoveryFixture(clock), b = recoveryFixture(clock)
  const frames = []
  const authority = {...a.authority,coverage:b.authority.coverage}
  const page = accountPage(state=>frames.push(state),authority)
  page.begin()(a.attest(observation('H2')))
  assert.ok(frames.every(state=>state.snapshot === undefined))
  authority.coverage = a.authority.coverage
  page.begin()(a.attest(observation('H2'),{previous:40,watermark:41}))
  assert.deepEqual(frames.at(-1).snapshot,observation('H2').body)
  page.clear('offline')
})

test('S07 failure to start verification also withdraws the previous display',()=>{
  const f = recoveryFixture({now:10})
  let last
  const page = accountPage(state=>{ last = state },f.authority)
  page.begin()(f.attest(observation('H2')))
  assert.deepEqual(last.snapshot,observation('H2').body)
  f.authority.startCheck = () => { throw new Error('unavailable') }
  const deliver = page.begin()
  assert.equal(last.snapshot,undefined)
  deliver(observation('H2'))
  assert.equal(last.snapshot,undefined)
})
