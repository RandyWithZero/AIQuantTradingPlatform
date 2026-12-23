import {recoveryFixture as pullOnly} from './pull-only.mjs'
import assert from 'node:assert/strict'
import {test} from 'node:test'
import {accountPage} from '../src/page.ts'
import {observation} from './account-cases.mjs'
import {recoveryFixture} from './recovery-fixture.mjs'

// Evidence is sampled without re-entering the display reader. A receipt can
// be deleted by a rejected check. A successful check can precede a failed arm.
let sequence=0
function open(id,clock={now:10},scenario='') {
  const instance=++sequence
  const f = recoveryFixture(clock)
  const commits = [], scheduled = []
  const authority = {...f.authority,schedule(delay,fire) {
    const task = {due:clock.now+delay,fire,cancelled:false}
    scheduled.push(task)
    return ()=>{ task.cancelled = true }
  }}
  function capture(state,origin) {
    const binding=f.binding(state,origin)
    const shown=binding===null ? null : binding.k ?? 'UNKNOWN'
    return {state,origin,binding,shown}
  }
  const page = accountPage((state,guard,origin)=>{
    commits.push(capture(state,origin))
  },authority)
  function expect(k,shown,last=commits.at(-1)) {
    assert.equal(f.watermark(),k,id)
    assert.equal(last.shown,shown,id)
    assert.deepEqual(last.state.snapshot,shown===null ? undefined : observation('H2').body,id)
  }
  function begin() {
    const {starts,checks} = f.calls
    const beforeK = f.watermark()
    const complete = page.begin()
    const started = f.calls.starts-starts
    return (body,step,expected)=>{
      const before = f.has(body)
      const index = f.calls.deletes.length
      const count=commits.length
      complete(body)
      const last=commits.at(-1)
      const result = [started,f.calls.checks-checks,before,
        f.calls.deletes[index] ?? 'not-called',f.has(body),f.watermark(),commits.at(-1).shown]
      console.log(JSON.stringify({scenario,id,instance,step,now:clock.now,epoch:f.session.epoch,
        beforeK,result,commitDelta:commits.length-count,issued:f.ticket(body)??null,
        request:f.calls.starts,shownTicket:last.binding,commits:commits.length}))
      assert.equal(f.calls.deletes.length-index,expected[1])
      if (expected[6]!==null) assert.equal(last.binding,f.ticket(body))
      assert.deepEqual(result,expected,step)
      expect(expected[5],expected[6])
      return complete
    }
  }
  function read(previous,step='fresh') {
    const k = previous+1
    const deliver = begin()
    const body = f.attest(observation('H2'),{previous,watermark:k})
    const complete = deliver(body,step,[1,1,true,true,false,k,k])
    return {complete,body,alarm:scheduled.at(-1),proof:f.authority.coverage()}
  }
  expect(40,null)
  return {id,f,page,authority,commits,scheduled,begin,read,expect,capture}
}
const held = k=>[0,0,true,'not-called',true,k,null]
const rejected = k=>[1,1,true,true,false,k,null]
const absent = k=>[1,1,false,false,false,k,null]

for (const id of ['A','B']) {
  for (const corrected of [1,2]) test('P02 '+id+' reject foreign 9, resume local '+corrected,()=>{
    const p=open(id), peer=recoveryFixture(p.f.clock)
    peer.session.epoch=9
    p.authority.coverage=peer.authority.coverage
    p.begin()(p.f.attest(observation('H2')),'foreign 9',rejected(40))
    p.authority.coverage=p.f.authority.coverage
    p.f.session.epoch=corrected
    p.f.clock.now++
    p.read(40,'corrected local')
    peer.abortOnly()
    p.expect(41,41)
  })

  test('R01 '+id+' same bytes cannot substitute a prior display ticket',()=>{
    const p=open(id)
    p.read(40)
    const stale=p.commits.at(-1)
    p.f.clock.now++
    p.read(41)
    const fresh=p.commits.at(-1)
    assert.deepEqual(stale.state.snapshot,fresh.state.snapshot)
    assert.notEqual(stale.binding,fresh.binding)
    assert.equal(p.f.watermark(),42)
    // Inject the old presentation into the very same capture path AFTER
    // verification has reached 42. A watermark-based capture would report 42.
    const wrong=p.capture(stale.state,stale.origin)
    assert.equal(wrong.shown,41)
    assert.throws(()=>p.expect(42,42,wrong),assert.AssertionError)
    assert.equal(p.capture(stale.state,undefined).shown,'UNKNOWN')
    p.expect(42,42,fresh)
    assert.equal(p.f.binding(fresh.state,undefined),'UNKNOWN')
  })

  for (const refuse of [false,true]) test('P02 pure abort '+id+' source refusal='+refuse,()=>{
    const p = open(id), {f} = p
    const deliver = p.begin()
    const old = f.attest(observation('H2'))
    const prior = f.authority.coverage()
    f.abortOnly(refuse)
    assert.equal(prior.signal.aborted,true)
    deliver(old,'old in flight',[1,0,true,'not-called',true,40,null])
    assert.deepEqual([f.session.allowed,f.session.epoch],[true,1])
    f.clock.now++
    const next = f.authority.coverage()
    if (refuse) assert.equal(next,undefined)
    else {
      assert.equal(next.epoch,1)
      assert.notEqual(next.signal,prior.signal)
      assert.equal(next.signal.aborted,false)
    }
    p.begin()(f.attest(observation('H2')),'same epoch must never show',held(40))
    assert.ok(p.commits.every(c=>!c.state.snapshot))
    f.clock.now++
    f.session.epoch = 2
    p.read(40,'epoch 2 only')
  })

  test('P02 source withdrawal also seals the epoch '+id,()=>{
    const p=open(id), {f}=p
    const finish=p.begin(), old=f.attest(observation('H2'))
    f.session.allowed=false
    finish(old,'withdrawn',[1,0,true,'not-called',true,40,null])
    f.session.allowed=true
    f.clock.now++
    p.begin()(f.attest(observation('H2')),'same epoch',held(40))
    f.session.epoch++
    f.clock.now++
    p.read(40)
  })

  for (const fault of ['missing','empty','throws','aborted','invalid epoch','start throws',
    'other signal','wrong epoch','missing bound','margin','grant signal','grant bound','schedule']) {
    test('P02 '+id+' '+fault,()=>{
      const p = open(id), {f,authority:a} = p
      const original = {...a}
      let attempts = 0
      const pre = ['missing','empty','throws','aborted','invalid epoch','start throws'].includes(fault)
      const post = ['grant signal','grant bound','schedule'].includes(fault)
      const fail = ()=>{throw Error('synthetic failure')}
      if (fault==='missing') delete a.coverage
      if (fault==='empty') a.coverage = ()=>undefined
      if (fault==='throws') a.coverage = fail
      if (fault==='aborted') a.coverage = ()=>({epoch:1,signal:AbortSignal.abort()})
      if (fault==='invalid epoch') a.coverage = ()=>({...original.coverage(),epoch:NaN})
      if (fault==='start throws') a.startCheck = fail
      if (fault==='other signal') a.coverage = recoveryFixture(f.clock).authority.coverage
      if (fault==='wrong epoch') {
        f.session.epoch=2
        a.coverage=()=>({...original.coverage(),epoch:1})
      }
      if (fault==='missing bound') f.session.clearBound=undefined
      if (fault==='margin') f.session.clearBound=1000
      if (fault.startsWith('grant ')) a.startCheck = proof=>{
        const check = original.startCheck(proof)
        return body=>{
          const grant=check(body)
          if (fault==='grant signal') return {...grant,signal:new AbortController().signal}
          return {...grant,clearBound:undefined}
        }
      }
      if (fault==='schedule') a.schedule=()=>{attempts++;fail()}
      // Count calls entering even a deliberately throwing startCheck.
      const start=a.startCheck
      if (fault==='start throws') a.startCheck=proof=>{f.calls.starts++;return start(proof)}
      const expected = pre ? held(40) : rejected(post?41:40)
      if (fault==='start throws') expected[0]=1
      p.begin()(f.attest(observation('H2')),fault,expected)
      assert.equal(attempts,Number(fault==='schedule'))
      assert.equal(p.scheduled.length,0)
      console.log('P02 schedule',{id,fault,attempts,armed:p.scheduled.length})
      assert.ok(p.commits.every(c=>!c.state.snapshot))
      Object.assign(a,original)
      if (f.session.clearBound!==1) {
        f.session.clearBound=1
        f.session.epoch++ // restoring a revoked source requires a new epoch
      }
      f.clock.now++
      if (post) {
        p.begin()(f.attest(observation('H2'),{previous:40,watermark:41}),'already advanced',rejected(41))
        f.clock.now++
      }
      p.read(post?41:40)
    })
  }

  // Keep the 812ac15 pull-only fixture byte-identical. It has no K accessor.
  test('P01 original '+id,()=>{
    const f=pullOnly({now:10})
    const frames=[]
    let starts=0,checks=0
    const page=accountPage(s=>frames.push([!!s.snapshot,!!s.snapshot?.hold]),{
      ...f.authority,startCheck(proof){
        starts++
        const verify=f.authority.startCheck(proof)
        return body=>{checks++;return verify(body)}
      },
    })
    for (let i=0;i<2;i++) {
      const done=page.begin()
      done(f.attest(observation('H2')))
      f.clock.now++
    }
    console.log('P01',id,{frames,starts,checks,verified:'UNKNOWN',shown:null})
    assert.deepEqual([starts,checks],[0,0])
    assert.deepEqual(frames,Array.from({length:5},()=>[false,false]))
  })

  test('P01 '+id+' pull-only verifier sees no tickets',()=>{
    const p = open(id), {f} = p
    delete p.authority.coverage
    for(let i=0;i<2;i++) {
      p.begin()(f.attest(observation('H2')),'pull only',held(40))
      f.clock.now++
    }
    assert.deepEqual(p.commits.map(c=>[!!c.state.snapshot,!!c.state.snapshot?.hold]),
      Array.from({length:5},()=>[false,false]))
  })
}

const faults = {
  subject:{subject:'other'}, scope:{scope:'SIMULATOR/B'}, epoch:{epoch:1},
  source:{source:'other'},stream:{stream:'other'}, full:{full:false},
  previous:{previous:40},jump:{watermark:43}, 'nonadvancing and before begin':{asOf:10},
  future:{asOf:14}, expiry:{expires:13}, role:{}, permission:{}, request:{}, tamper:{},
  clone:{}, bare:{}, cached:{}, 'display permission':{}, 'peer signal':{},
}
for (const id of ['A','B']) for (const [fault,patch] of Object.entries(faults)) test('R01 '+id+' '+fault,()=>{
  const p = open(id), {f}=p
  const idle=open(id==='A'?'B':'A',f.clock)
  const old=p.read(40)
  idle.read(40)
  f.clock.now=11
  idle.f.session.allowed=false
  idle.expect(41,null)
  f.session.allowed=false
  f.session.allowed=true
  p.begin()(f.attest(observation('H2')),'old epoch',held(41))
  f.session.epoch=2
  p.expect(41,null)
  f.clock.now=13
  if (fault==='permission') f.session.permission='audit:read'
  if (fault==='peer signal') {
    const peer=recoveryFixture(f.clock)
    peer.session.epoch=2
    p.authority.coverage=peer.authority.coverage
  }
  if (fault==='request') {
    const {starts,checks}=f.calls
    p.page.begin()
    const delta=[f.calls.starts-starts,f.calls.checks-checks]
    console.log('R01 request preparation',{id,delta,request:f.calls.starts})
    assert.deepEqual(delta,[1,0])
    p.expect(41,null)
  }
  const key = observation('H2')
  if (fault==='role') key.read.role='AUDITOR'
  if (fault==='display permission') key.read.permission='audit:read'
  const deliver = fault==='request' ? null : p.begin()
  if (!['bare','cached'].includes(fault)) f.attest(key,patch)
  if (fault==='tamper') key.body.cash.HKD='12.35'
  const body = fault==='clone' ? structuredClone(key) : fault==='cached' ? old.body : key
  const expected = ['bare','cached','clone'].includes(fault) ? absent(41) : rejected(41)
  if (fault==='display permission') expected.splice(0,5,1,0,true,'not-called',true)
  const finish=deliver ?? p.begin()
  finish(body,fault,expected)
  idle.expect(41,null)
  if (fault==='clone') assert.equal(f.has(key),true)
  if (fault==='nonadvancing and before begin')
    console.log('asOf=10 prior=10 begin=13 both predicates violated; single cause UNKNOWN')
  if (fault==='permission') {
    f.session.permission='account:read'
    f.session.epoch++
  }
  p.authority.coverage=f.authority.coverage
  if (expected[3]===true) {
    f.clock.now++
    if (fault==='role') key.read.role='VIEWER'
    if (fault==='tamper') key.body.cash.HKD='12.34'
    p.begin()(body,'deleted object',absent(41))
  }
  f.clock.now++
  p.read(41)
  idle.expect(41,null)
})

for (const id of ['A','B']) test('N03 '+id+' peer receipt survives borrowing',()=>{
  const clock={now:10}
  const a=open(id,clock), b=open(id==='A'?'B':'A',clock)
  a.read(40)
  a.page.clear('offline')
  clock.now++
  a.begin()(observation('H2'),'bare old',[0,0,false,'not-called',false,41,null])
  a.begin()(a.f.attest(observation('H2')),'old attested',held(41))
  a.f.session.epoch++
  a.expect(41,null)
  a.begin()(observation('H2'),'bare new',absent(41))
  const finish=b.begin(), valid=b.f.attest(observation('H2'))
  const binding={current:true,payload:true,epoch:1,scope:'SIMULATOR/A',subject:'synthetic-viewer',
    previous:40,watermark:41,source:'LOCAL_SIM',stream:'ledger-A',full:true,asOf:11,expires:1011}
  function unchanged(){
    b.expect(40,null)
    assert.deepEqual(b.f.inspect(valid),binding)
    assert.equal(b.f.calls.checks,0)
    assert.ok(clock.now+b.f.session.clearBound<Math.min(binding.expires,b.f.session.expires))
  }
  unchanged()
  a.begin()(valid,'borrowed',absent(41))
  unchanged()
  clock.now++
  a.read(41)
  unchanged()
  finish(valid,'owner',[1,1,true,true,false,41,41])
})

const noticeCases = ['I','II-verified','II-unknown',
  'II-offer-peer','II-offer-missing','II-offer-throws',
  'II-owner-peer','II-owner-missing','II-owner-throws','II-invalid-grant','II-cutoff']
for (const abortOrder of ['AB','BA'])
for (const reason of ['offline','revoke']) for (const first of ['A','B']) {
  for (const recover of ['A','B']) for (const order of noticeCases) {
    const name=['R02',reason,first,recover,order]
    test([...name,'abort='+abortOrder].join(' '),()=>{
      const clock = {now:10}
      const scenario=[...name,'abort='+abortOrder].join('/')
      const pages = {A:open('A',clock,scenario),B:open('B',clock,scenario)}
      const early=pages[first], late=pages[first==='A'?'B':'A']
      const saved = Object.values(pages).map(p=>[p,p.read(40)])
      clock.now=11
      const observed=[]
      for (const [p,old] of saved)
        old.proof.signal.addEventListener('abort',()=>observed.push(p.id),{once:true})
      for (const [i,id] of [...abortOrder].entries()) {
        pages[id].f.session.allowed=false
        assert.equal(observed.join(''),abortOrder.slice(0,i+1))
        pages[id].expect(41,null)
        pages[abortOrder[1-i]].expect(41,i===0?41:null)
      }
      early.page.clear(reason)
      clock.now=12
      if (order==='I') late.page.clear(reason)
      for (const [p] of saved) {
        p.expect(41,null)
        Object.assign(p.f.session,{epoch:2,allowed:true})
        p.expect(41,null)
      }
      if (order==='II-cutoff') late.f.session.expires=18 // clearBound=1, alarm not delivered
      if (order==='II-invalid-grant') {
        const start=late.authority.startCheck
        late.authority.startCheck=proof=>{
          const check=start(proof)
          return response=>{
            const grant=check(response)
            return grant && {...grant,valid:()=>(proof.epoch!==2 || clock.now<17) && grant.valid()}
          }
        }
      }
      const one=pages[recover], two=pages[recover==='A'?'B':'A']
      clock.now=13
      const firstAlarm=one.read(41).alarm
      two.expect(41,null)
      clock.now=14
      const secondAlarm=two.read(41).alarm
      console.log('R02 order',{scenario,abort:observed,noticeOrder:[early.id,late.id],restore:[one.id,two.id]})
      function expireBoth() {
        const queue=[{p:one,alarm:firstAlarm},{p:two,alarm:secondAlarm}]
          .sort((x,y)=>x.alarm.due-y.alarm.due)
        assert.deepEqual(queue.map(x=>[x.p.id,x.alarm.due]),[[one.id,1012],[two.id,1013]])
        for (const [i,{p,alarm}] of queue.entries()) {
          const {p:peer,alarm:other}=queue[1-i]
          p.expect(42,42)
          peer.expect(42,i===0?42:null)
          assert.equal(p.scheduled.at(-1),alarm)
          assert.equal(alarm.cancelled,false)
          const prior=peer.commits.at(-1)
          const {binding}=prior
          const state=structuredClone(prior.state)
          const counts=q=>[q.f.calls.starts,q.f.calls.checks,q.f.calls.deletes.length,
            q.commits.length,q.scheduled.length]
          const targetBefore=counts(p), peerBefore=counts(peer)
          clock.now=alarm.due
          alarm.fire()
          const delta=(q,base)=>counts(q).map((n,j)=>n-base[j])
          const targetDelta=delta(p,targetBefore), peerDelta=delta(peer,peerBefore)
          console.log('R02 expiry',{scenario,due:clock.now,target:p.id,targetDelta,peer:peer.id,peerDelta})
          assert.deepEqual(targetDelta,[0,0,0,1,0])
          assert.deepEqual(peerDelta,[0,0,0,0,0])
          p.expect(42,null)
          assert.equal(p.commits.at(-1).binding,null)
          assert.equal(p.commits.at(-1).state.snapshot?.hold,undefined)
          assert.equal(alarm.cancelled,true)
          assert.equal(peer.commits.at(-1),prior)
          assert.deepEqual(prior.state,state)
          assert.equal(prior.binding,binding)
          peer.expect(42,i===0?42:null)
          assert.equal(peer.scheduled.at(-1),other)
          assert.equal(other.due,i===0?1013:1012)
          assert.equal(other.cancelled,i===1)
        }
      }
      for (const time of [15,16]) {
        clock.now=time
        for (const [p,old] of saved) {
          const counts=()=>[p.f.calls.starts,p.f.calls.checks,p.f.calls.deletes.length,p.commits.length]
          const before=counts()
          const binding=p.commits.at(-1).binding
          assert.equal(old.alarm.cancelled,true)
          if(time===15) old.complete(old.body)
          else old.alarm.fire()
          const delta=counts().map((n,i)=>n-before[i])
          console.log('R02 stale',{scenario,id:p.id,time,delta,ticket:p.f.ticket(old.body),binding})
          assert.deepEqual(delta,[0,0,0,0])
          assert.equal(p.commits.at(-1).binding,binding)
          p.expect(42,42)
        }
      }
      if (order==='I') return expireBoth()
      clock.now=17
      const previous=saved.find(([p])=>p===late)[1].proof
      assert.equal(previous.epoch,1)
      assert.equal(previous.signal.aborted,true)
      const keep=order==='II-verified' || order.startsWith('II-offer-')
      const a=late.authority
      const original={...a}
      let offerCalls=0
      if (order==='II-offer-peer') a.coverage=()=>{offerCalls++;return early.authority.coverage()}
      if (order==='II-offer-missing') delete a.coverage
      if (order==='II-offer-throws') a.coverage=()=>{offerCalls++;throw Error('bad offer')}
      if (order==='II-owner-peer') a.localCoverage=early.authority.localCoverage
      if (order==='II-owner-missing') delete a.localCoverage
      if (order==='II-owner-throws') a.localCoverage=()=>{throw Error('unavailable owner')}
      const before=saved.map(([p])=>{
        p.expect(42,42)
        const alarm=p.scheduled.at(-1), last=p.commits.at(-1)
        assert.equal(last.binding.epoch,2)
        assert.equal(last.state.snapshot.hold,'NEEDS_REVIEW')
        assert.equal(alarm.due,p===late && order==='II-cutoff'?17:(p===one?13:14)+999)
        assert.equal(alarm.cancelled,false)
        const counts=()=>[p.f.calls.starts,p.f.calls.checks,p.f.calls.deletes.length,
          p.commits.length,p.scheduled.length]
        return {p,last,alarm,due:alarm.due,counts,prior:counts()}
      })
      late.page.clear(reason,order==='II-unknown'?undefined:previous)
      assert.equal(offerCalls,0)
      for (const {p,last,alarm,due,counts,prior} of before) {
        const cleared=p===late && !keep
        const delta=counts().map((n,i)=>n-prior[i])
        console.log('R02 notice',{scenario,id:p.id,time:clock.now,delta,due,
          cancelled:alarm.cancelled,binding:p.commits.at(-1).binding})
        assert.deepEqual(delta,[0,0,0,Number(cleared),0])
        assert.equal(p.scheduled.at(-1),alarm)
        assert.equal(alarm.due,due)
        assert.equal(alarm.cancelled,cleared)
        if (cleared) assert.equal(p.commits.at(-1).binding,null)
        else assert.equal(p.commits.at(-1),last)
        p.expect(42,cleared?null:42)
      }
      if (keep) return expireBoth()
      Object.assign(a,original)
      if (order==='II-cutoff') late.f.session.expires=60010
      clock.now=18
      late.begin()(late.f.attest(observation('H2')),'sealed 2',held(42))
      clock.now=19
      late.f.session.epoch=3
      late.read(42)
      early.expect(42,42)
    })
  }
}

for (const notice of ['current','unknown','malformed','peer','expired']) test('R02 clear '+notice,()=>{
  const p=open('A'),peer=open('B')
  const old=p.read(40), other=peer.read(40)
  p.f.abortOnly()
  peer.f.abortOnly()
  p.f.session.epoch++
  p.f.clock.now++
  const current=p.read(41)
  if(notice==='expired') p.f.clock.now+=999
  p.page.clear('revoke', {current:current.proof,unknown:undefined,malformed:{signal:other.proof.signal},peer:other.proof,expired:old.proof}[notice])
  p.expect(42,null)
})

for (const id of ['A','B']) {
  for (const mode of ['continuous','abort','refuse','foreign-between']) {
    test('P02 '+id+' first rejection then '+mode,()=>{
      const p=open(id,{now:10},'P02/rejected/'+mode)
      const {f}=p
      const signal=f.authority.coverage().signal
      const finish=p.begin()
      const bad=f.attest(observation('H2'),{previous:39})
      finish(bad,'reject previous 39',rejected(40))
      assert.deepEqual([f.calls.starts,f.calls.checks,f.calls.deletes],[1,1,[true]])
      assert.equal(f.has(bad),false)
      assert.equal(signal.aborted,false)
      assert.equal(p.scheduled.length,0)
      p.expect(40,null)

      if (mode==='continuous') {
        f.clock.now=11
        assert.equal(f.authority.coverage().signal,signal)
        p.read(40,'no interruption: same epoch and new ticket')
        return
      }
      if (mode==='foreign-between') {
        const peer=recoveryFixture(f.clock)
        peer.session.epoch=9
        p.authority.coverage=peer.authority.coverage
        p.begin()(f.attest(observation('H2')),'foreign 9 between rejection and loss',rejected(40))
        p.authority.coverage=f.authority.coverage
      }
      f.abortOnly(mode==='refuse')
      assert.equal(signal.aborted,true)
      assert.deepEqual([f.session.epoch,f.session.allowed],[1,true])
      f.clock.now=11
      const next=f.authority.coverage()
      if (mode==='refuse') assert.equal(next,undefined)
      else {
        assert.equal(next.epoch,1)
        assert.notEqual(next.signal,signal)
        assert.equal(next.signal.aborted,false)
      }
      const deliver=p.begin()
      const blocked=f.attest(observation('H2'),{previous:40,watermark:41})
      deliver(blocked,'interrupted epoch 1',held(40))
      assert.equal(f.has(blocked),true)
      assert.equal(p.scheduled.length,0)
      assert.ok(p.commits.every(c=>!c.state.snapshot && c.binding===null))
      f.clock.now=12
      f.session.epoch=2
      p.expect(40,null)
      const fresh=p.read(40,'new epoch 2 only')
      assert.notEqual(fresh.body,blocked)
      assert.equal(f.has(blocked),true)
      assert.equal(p.commits.at(-1).binding.epoch,2)
      assert.equal(p.commits.at(-1).state.snapshot.hold,'NEEDS_REVIEW')
    })
  }

  test('P02 '+id+' interruption after first rejection of a later epoch',()=>{
    const p=open(id,{now:10},'P02/later')
    const {f}=p
    p.read(40)
    f.clock.now++
    f.session.epoch=2
    p.expect(41,null)
    const blankFrom=p.commits.length
    const reject=p.begin()
    reject(f.attest(observation('H2'),{previous:40}),'bad predecessor after withdrawal',rejected(41))
    f.abortOnly()
    f.clock.now++
    const retry=p.begin()
    const blocked=f.attest(observation('H2'))
    retry(blocked,'interrupted epoch 2',held(41))
    assert.ok(p.commits.slice(blankFrom).every(c=>!c.state.snapshot && c.binding===null))
    f.session.epoch=3
    f.clock.now++
    p.read(41,'epoch 3 only')
    assert.equal(f.has(blocked),true)
    assert.equal(p.commits.at(-1).binding.epoch,3)
  })
}

for (const id of ['A','B']) {
  for (const first of ['local','mislabeled']) for (const abort of [true,false]) {
    test('P02 '+id+' same signal first='+first+' abort='+abort,()=>{
      const p=open(id,{now:10},'P02/signal/'+first+'/'+abort)
      const {f}=p
      const s=f.authority.coverage().signal
      const local=f.authority.coverage
      for (const kind of [first,first==='local'?'mislabeled':'local']) {
        p.authority.coverage=kind==='local' ? local : ()=>({epoch:9,signal:s})
        const reject=p.begin()
        // Each rejection has just one faulty field.
        const ticket=f.attest(observation('H2'),kind==='local'?{previous:39}:{})
        reject(ticket,kind,rejected(40))
        assert.equal(f.has(ticket),false)
        assert.deepEqual(f.authority.localCoverage(),{epoch:1,signal:s})
        assert.equal(f.authority.localCoverage().signal,s)
        f.clock.now++
      }
      p.authority.coverage=local
      if (abort) {
        f.abortOnly()
        assert.equal(s.aborted,true)
        const next=local()
        assert.equal(next.epoch,1)
        assert.notEqual(next.signal,s)
        const retry=p.begin()
        const ticket=f.attest(observation('H2'))
        retry(ticket,'same local epoch sealed',held(40))
        assert.equal(f.has(ticket),true)
        f.session.epoch=2
        f.clock.now++
      } else {
        assert.equal(local().signal,s)
        assert.equal(s.aborted,false)
      }
      assert.ok(p.commits.every(c=>!c.state.snapshot && c.binding===null))
      assert.equal(p.scheduled.length,0)
      p.read(40,'trusted local read')
      assert.equal(p.commits.at(-1).binding.epoch,abort?2:1)
    })
  }

  for (const order of ['peer-first','via-local-1','page-first','explicit-withdrawal']) {
    test('P02 '+id+' peer 9 then local 9 '+order,()=>{
      const p=open(id,{now:10},'P02/peer/'+order)
      const {f}=p
      const other=open(id==='A'?'B':'A',f.clock,'P02/independent/'+order)
      other.f.session.epoch=9
      const peer=other.read(40)
      const own=f.authority.coverage()
      assert.notEqual(own.signal,peer.proof.signal)
      p.authority.coverage=other.f.authority.coverage
      p.begin()(f.attest(observation('H2')),'reject peer 9',rejected(40))
      p.authority.coverage=f.authority.coverage
      if (order==='explicit-withdrawal') p.page.clear('offline')
      if (order!=='page-first') {
        other.f.abortOnly()
        other.expect(41,null)
        p.expect(40,null)
      }
      assert.equal(own.signal.aborted,false)
      assert.ok(p.commits.every(c=>!c.state.snapshot && c.binding===null))
      if (order==='via-local-1') {
        f.clock.now++
        p.read(40,'local 1 unaffected')
      }
      f.session.epoch=9
      f.clock.now++
      const k=order==='via-local-1'?41:40
      p.expect(k,null)
      const fresh=p.read(k,'independent local 9')
      assert.equal(p.commits.at(-1).binding.epoch,9)
      assert.notEqual(fresh.proof.signal,peer.proof.signal)
      if (order==='page-first') {
        other.expect(41,41)
        other.f.abortOnly()
        other.expect(41,null)
      }
      p.expect(k+1,k+1)
    })
  }

  for (const when of ['begin','delivery']) test('P02 '+id+' no owner at '+when,()=>{
    const p=open(id,{now:10},'P02/unknown/'+when)
    const {f}=p
    if (when==='begin') delete p.authority.localCoverage
    const deliver=p.begin()
    const body=f.attest(observation('H2'))
    delete p.authority.localCoverage
    deliver(body,'missing trusted binding',[Number(when==='delivery'),0,true,'not-called',true,40,null])
    assert.ok(p.commits.every(c=>!c.state.snapshot && c.binding===null))
    p.authority.localCoverage=f.authority.localCoverage
    p.page.repaint()
    p.expect(40,null)
    f.session.epoch=2
    f.clock.now++
    p.read(40,'new binding and fresh receipt')
    assert.equal(f.has(body),true)
    assert.equal(p.commits.at(-1).binding.epoch,2)
  })
}
