import assert from 'node:assert/strict'
import {mountReadOnly} from '../src/entry.js'
import {recoveryFixture} from './recovery-fixture.mjs'
import {observation} from './account-cases.mjs'
import {snapshot,cleared} from './screen.mjs'
import {checkRows} from './s07-evidence.mjs'

const names = ['A','B']
const blank = 'No snapshot', full = 'H2', lost = 'Stale · Read interrupted'
const rejected = 'Stale · New snapshot unverified'
const boundaries = ['hidden','pagehide','visibleFirst','showFirst','lateA','lateB']

// Same root lookup, global preference, lifecycle wiring and controller factory
// as sample.jsx. Substitute only synthetic host inputs and the React SSR sink.
export function checkEntry(markup,project,marketRows,requests) {
  const previous = [globalThis.window,globalThis.document]
  try {
    for (const initial of ['zh-CN','en'])
      for (const mode of ['noGuardA','noGuardB','detached','expiry','removeA','removeB','AB','BA','deniedA','deniedB',...boundaries])
        scenario(initial,mode)
  } finally {
    for (const [i,key] of ['window','document'].entries()) {
      if (previous[i]===undefined) delete globalThis[key]
      else globalThis[key]=previous[i]
    }
  }

  function scenario(initial,mode) {
    let stored = initial
    globalThis.window = Object.assign(new EventTarget(),{localStorage:{
      getItem:()=>stored,setItem:(_,value)=>{stored=value},
    }})
    const doc = globalThis.document = Object.assign(new EventTarget(),{
      visibilityState:'visible',documentElement:{},
      getElementById:id=>id==='app'?roots.A:id==='app-peer'?roots.B:null,
    })
    const roots = {A:{ownerDocument:doc,isConnected:true},B:{ownerDocument:doc,isConnected:mode!=='detached'}}
    const clock = {now:10}
    const f = {A:recoveryFixture(clock),B:recoveryFixture(clock)}
    const proof = ()=>({A:f.A.authority.localCoverage(),B:f.B.authority.localCoverage(),localOnly:()=>undefined})
    function host() {
      const connection = new AbortController(), removal = new AbortController()
      return {connection,removal,lifetime:connection.signal,beforeDetach:(a,b)=>
        a===roots.A && b===roots.B && !mode.startsWith('noGuard') ? removal.signal : undefined}
    }
    const owner = host(), trace = [], calls = {A:[],B:[]}, due = {A:[],B:[]}
    const sources = {}
    for (const n of names) sources[n] = {...f[n].authority,
      now(){trace.push('check '+n);return clock.now},
      schedule(delay){due[n].push(clock.now+delay);return ()=>{}},
    }
    const original = proof()
    const entry = mountReadOnly((node,language)=>{
      const n = node===roots.A?'A':'B'
      assert.equal(node,roots[n])
      return (state,guard,origin)=>{
        trace.push('commit '+n)
        const locale = language.preference.locale
        const html = markup(state,locale,guard)
        const view = {...project(html),locale,rows:marketRows(html)}
        view.values = view.books.length
        calls[n].push({view,binding:f[n].binding(state,origin)})
      }
    },sources,original,owner)
    const counts = ()=>names.map(n=>calls[n].length)
    const current = n=>calls[n].at(-1)
    const tickets = {A:null,B:null}
    function inspect(step,labels) {
      for (const n of names) {
        const {view,binding} = current(n)
        assert.equal(view.locale,stored)
        if (labels[n]===full) snapshot(full,stored,view)
        else cleared('empty',stored,labels[n],view)
        assert.equal(binding,labels[n]===full?tickets[n]:null)
        assert.equal(f[n].watermark(),tickets[n]?.k??40)
        console.log(JSON.stringify({initial,mode,step,n,locale:stored,commits:calls[n].length,
          values:view.values,warnings:view.alerts.length,binding,k:f[n].watermark(),due:due[n],physical:'BLOCKED'}))
      }
      checkRows(names.map(n=>current(n).view),{A:labels.A===full?full:'empty',B:labels.B===full?full:'empty'})
      assert.equal(requests(),0)
    }
    function switchBoth(label) {
      const before = counts(), next = stored==='en'?'zh-CN':'en'
      const reads = ()=>JSON.stringify(names.map(n=>[due[n],f[n].calls]))
      const unchanged = reads()
      const expected = names.flatMap(n=>current(n).binding?['check '+n,'commit '+n]:['commit '+n])
      trace.length = 0
      entry.language.select(next)
      assert.deepEqual(trace,expected)
      assert.equal(stored,next)
      assert.equal(doc.documentElement.lang,next)
      assert.deepEqual(counts(),before.map(c=>c+1))
      assert.equal(reads(),unchanged)
      inspect('global switch',{A:label,B:label})
    }
    function read(n,k) {
      const accept = entry.pages[n].begin()
      const receipt = f[n].attest(observation('H2'))
      accept(receipt)
      tickets[n] = f[n].ticket(receipt)
      assert.equal(tickets[n].k,k)
      assert.equal(tickets[n].epoch,k===41?1:2)
      assert.equal(f[n].has(receipt),false)
      assert.equal(current(n).binding,tickets[n])
    }
    assert.deepEqual(counts(),[1,1])
    inspect('initial',{A:blank,B:blank})
    if (mode.startsWith('noGuard') || mode==='detached') {
      assert.equal(entry.issue,undefined)
      for (const n of names) {
        assert.equal(entry.pages[n].begin(),undefined)
        assert.equal(f[n].calls.starts,0)
      }
      switchBoth(blank)
      if (mode.startsWith('noGuard')) roots[mode.at(-1)].isConnected = false
      assert.deepEqual(counts(),[2,2])
      inspect('no synchronous guard',{A:blank,B:blank})
      return
    }
    for (const n of names) read(n,41)
    assert.deepEqual(counts(),[3,3])
    assert.deepEqual(due,{A:[1009],B:[1009]})
    inspect('verified',{A:full,B:full})
    clock.now++
    switchBoth(full)
    if (boundaries.includes(mode)) return rebuildBoundary()
    if (mode==='expiry') {
      clock.now = 1009
      switchBoth('Stale · Read no longer verified')
      return
    }
    const old = {...entry.pages}
    const removing = mode.startsWith('remove')
    if (removing) owner.removal.abort()
    else owner.connection.abort()
    // No read, navigation, timer or repaint between withdrawal and this check.
    assert.deepEqual(counts(),[5,5])
    for (const n of names) {
      assert.equal(roots[n].isConnected,true)
      assert.equal(original[n].signal.aborted,false)
    }
    inspect('withdrawn',{A:lost,B:lost})
    for (const n of names) assert.equal(old[n].begin(),undefined)
    if (removing) {
      roots[mode.at(-1)].isConnected = false
      assert.deepEqual(counts(),[5,5])
      inspect('detached',{A:lost,B:lost})
      return
    }

    const order = mode==='BA'?['B','A']:names
    const next = host()
    assert.equal(entry.rebuild(proof(),next),false)
    f[order[0]].session.epoch = 2
    assert.equal(entry.rebuild(proof(),next),false)
    assert.deepEqual(counts(),[5,5])
    inspect('one old generation',{A:lost,B:lost})
    f[order[1]].session.epoch = 2
    if (mode.startsWith('denied')) f[mode.at(-1)].session.role = 'UNAUTHORIZED'
    assert.equal(entry.rebuild(proof(),next),true)
    for (const n of names) old[n].repaint()
    assert.deepEqual(counts(),[6,6])
    const labels = {A:blank,B:blank}
    inspect('rebuilt',labels)
    if (mode.startsWith('denied')) {
      const n = mode.at(-1)
      entry.pages[n].begin()(f[n].attest(observation('H2')))
      labels[n] = rejected
      assert.deepEqual(counts(),n==='A'?[8,6]:[6,8])
      inspect('no new permission',labels)
      assert.deepEqual(f[n].calls.deletes,[true,true])
      assert.deepEqual(due[n],[1009])
      return
    }
    for (const [i,n] of order.entries()) {
      const peer = order[1-i], untouched = current(peer)
      const page = entry.pages[n]
      function refusal(step,count) {
        assert.equal(calls[n].length,count)
        assert.equal(current(peer),untouched)
        inspect(step,labels)
      }
      clock.now++
      // A foreign receipt, superseded request and skipped position must
      // each leave the original verified K intact before a new bound read.
      const stale = page.begin()
      const superseded = f[n].attest(observation('H2'))
      const accept = page.begin()
      const pending = current(n)
      assert.equal(calls[n].length,8)
      stale(superseded)
      assert.equal(current(n),pending)
      assert.equal(f[n].has(superseded),true)
      accept(superseded)
      labels[n] = rejected
      refusal('superseded',9)
      page.begin()(f[peer].attest(observation('H2')))
      refusal('peer receipt',11)
      page.begin()(f[n].attest(observation('H2'),{watermark:43}))
      refusal('gap',13)
      assert.deepEqual(due[n],[1009])
      assert.deepEqual(f[n].calls.deletes,[true,true,false,true])
      read(n,42)
      labels[n] = full
      inspect('fresh '+n,labels)
      assert.equal(current(peer),untouched)
      assert.equal(tickets[n].request,6)
      assert.deepEqual(f[n].calls.deletes,[true,true,false,true,true])
      assert.equal(calls[n].length,15)
      assert.deepEqual(due[n],[1009,clock.now+999])
    }
    switchBoth(full)

    function rebuildBoundary() {
      const late = mode.startsWith('late')
      const first = late ? mode.at(-1) : mode==='pagehide' || mode==='showFirst' ? 'B' : 'A'
      const second = first==='A' ? 'B' : 'A'
      const both = mode==='visibleFirst' || mode==='showFirst'
      const labels = {A:full,B:full}
      const expected = {A:4,B:4}
      function step(label,state) {
        if (state) for (const n of names) {
          expected[n]++
          labels[n] = state
        }
        assert.deepEqual(counts(),[expected.A,expected.B])
        inspect(label,labels)
      }
      function blocked(label) {
        for (const n of names) {
          assert.equal(entry.pages[n].begin(),undefined)
          assert.deepEqual([f[n].calls.starts,f[n].calls.checks,f[n].calls.deletes,due[n]],[1,1,[true],[1009]])
        }
        step(label)
      }
      function visibility(state) {
        doc.visibilityState = state
        doc.dispatchEvent(new Event('visibilitychange'))
        step(state,lost)
      }
      function show() {
        window.dispatchEvent(Object.assign(new Event('pageshow'),{persisted:true}))
        step('persisted pageshow',lost)
      }
      const source = f[first]
      let deliver, receipt
      if (late) {
        deliver = entry.pages[first].begin()
        receipt = source.attest(observation('H2'))
        assert.deepEqual(source.ticket(receipt),{ticket:2,request:2,epoch:1,k:42})
        expected[first]++
        labels[first] = 'Awaiting snapshot'
        step('generation 1 pending')
      } else {
        if (mode==='hidden' || mode==='visibleFirst') visibility('hidden')
        if (mode==='pagehide' || both) {
          window.dispatchEvent(new Event('pagehide'))
          step('pagehide',lost)
        }
        if (mode==='showFirst') visibility('hidden')
        blocked('before loss')
      }
      owner.connection.abort()
      step('closed',lost)
      for (const n of names) f[n].session.epoch = 2
      assert.equal(entry.rebuild(proof(),host()),true)
      step('generation 2',blank)
      if (late) {
        const peer = current(second)
        const untouched = JSON.stringify([f[second].calls,due[second]])
        function checkPeer() {
          assert.equal(current(second),peer)
          assert.equal(JSON.stringify([f[second].calls,due[second]]),untouched)
          assert.deepEqual(due[first],[1009])
        }
        deliver(receipt)
        step('old callback')
        assert.equal(source.has(receipt),true)
        assert.deepEqual([source.calls.starts,source.calls.checks,source.calls.deletes],[2,1,[true]])
        checkPeer()
        // Same tick and continuous K42. Change the callback, not the receipt.
        const accept = entry.pages[first].begin()
        expected[first]++
        labels[first] = 'Awaiting snapshot'
        step('generation 2 pending')
        assert.equal(source.has(receipt),true)
        checkPeer()
        accept(receipt)
        expected[first]++
        labels[first] = rejected
        step('new callback rejects generation 1')
        assert.equal(source.has(receipt),false)
        assert.deepEqual([source.calls.starts,source.calls.checks,source.calls.deletes],[3,2,[true,true]])
        checkPeer()
      } else {
        blocked('rebuilt while suspended')
        if (mode==='pagehide') {
          window.dispatchEvent(Object.assign(new Event('pageshow'),{persisted:false}))
          blocked('non-persisted pageshow')
          visibility('visible')
          blocked('still awaiting history return')
        }
        if (mode==='showFirst') {
          show()
          blocked('history returned while hidden')
        }
        if (mode!=='pagehide') {
          doc.visibilityState = 'visible'
          blocked('visible without visibilitychange')
          visibility('visible')
        }
        if (mode==='visibleFirst') blocked('visible but away')
        if (mode==='pagehide' || mode==='visibleFirst') show()
        assert.equal(doc.visibilityState,'visible')
        for (const n of names) assert.equal(f[n].calls.starts,1)
      }
      for (const n of [first,second]) {
        clock.now++
        read(n,42)
        assert.equal(tickets[n].request,late && n===first ? 4 : 2)
        assert.deepEqual(due[n],[1009,clock.now+999])
        expected[n]+=2
        labels[n] = full
        step('fresh '+n)
      }
    }
  }
}
