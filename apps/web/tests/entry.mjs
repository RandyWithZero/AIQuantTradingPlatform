import assert from 'node:assert/strict'
import {mountReadOnly} from '../src/entry.js'
import {recoveryFixture} from './recovery-fixture.mjs'
import {observation} from './account-cases.mjs'
import {snapshot,cleared} from './screen.mjs'
import {checkRows} from './s07-evidence.mjs'

const names = ['A','B']
const blank = 'No snapshot', full = 'H2', lost = 'Stale · Read interrupted'
const rejected = 'Stale · New snapshot unverified'
// [first reader, events before closing, events after rebuilding]. Only the
// final event may release both readers. A property write sends no event.
const freezes = {
  freeze:['A',['freeze'],['resume']],
  visibleBeforeResume:['B',['hidden','freeze'],['visible','resume']],
  resumeHidden:['A',['hidden','freeze'],['resume','visible']],
  resumeVisible:['B',['hidden','freeze'],['visibleOnly','resume']],
  showBeforeResume:['A',['pagehide','freeze'],['pageshow','resume']],
  resumeAway:['B',['freeze','pagehide'],['resume','pageshow']],
}
const boundaries = ['hidden','pagehide','visibleFirst','showFirst','lateA','lateB',...Object.keys(freezes)]

// Same root lookup, global preference, lifecycle wiring and controller factory
// as sample.jsx. Substitute only synthetic host inputs and the React SSR sink.
export function checkEntry(markup,project,marketRows,requests) {
  const previous = [globalThis.window,globalThis.document]
  try {
    for (const initial of ['zh-CN','en']) {
      scenario(initial,'hiddenAtMount')
      for (const mode of ['noGuardA','noGuardB','detached','expiry','removeA','removeB','AB','BA','deniedA','deniedB',...boundaries])
        scenario(initial,mode)
      for (const n of names) {
        scenario(initial,'epochMatch'+n,2)
        scenario(initial,'epochOnly'+n,1)
      }
    }
  } finally {
    for (const [i,key] of ['window','document'].entries()) {
      if (previous[i]===undefined) delete globalThis[key]
      else globalThis[key]=previous[i]
    }
  }

  function scenario(initial,mode,receiptEpoch) {
    let stored = initial
    globalThis.window = Object.assign(new EventTarget(),{localStorage:{
      getItem:()=>stored,setItem:(_,value)=>{stored=value},
    }})
    const doc = globalThis.document = Object.assign(new EventTarget(),{
      visibilityState:mode==='hiddenAtMount'?'hidden':'visible',documentElement:{},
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
    if (mode==='hiddenAtMount') {
      assert.deepEqual(counts(),[2,2])
      for (const n of names) {
        cleared(n,initial,blank,calls[n][0].view)
        assert.equal(calls[n][0].binding,null)
        assert.equal(entry.pages[n].begin(),undefined)
      }
      inspect('initial suspension',{A:lost,B:lost})
      switchBoth(lost)
      doc.visibilityState = 'visible'
      doc.dispatchEvent(new Event('resume')) // No preceding freeze.
      assert.deepEqual(counts(),[3,3])
      for (const n of names) assert.equal(entry.pages[n].begin(),undefined)
      doc.dispatchEvent(new Event('visibilitychange'))
      assert.deepEqual(counts(),[4,4])
      inspect('visible before fresh reads',{A:lost,B:lost})
      for (const n of names) assert.deepEqual([f[n].calls.starts,f[n].calls.checks,due[n]],[0,0,[]])
      read('A',41)
      assert.deepEqual(counts(),[6,4])
      assert.deepEqual([f.B.calls.starts,f.B.calls.checks,due.B],[0,0,[]])
      inspect('only A verified',{A:full,B:lost})
      read('B',41)
      assert.deepEqual(counts(),[6,6])
      assert.deepEqual(due,{A:[1009],B:[1009]})
      inspect('both verified',{A:full,B:full})
      return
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
    const renewed = proof()
    assert.equal(entry.rebuild(renewed,next),true)
    for (const n of names) old[n].repaint()
    assert.deepEqual(counts(),[6,6])
    const labels = {A:blank,B:blank}
    inspect('rebuilt',labels)
    if (receiptEpoch!==undefined) return checkEpoch(mode.at(-1),receiptEpoch,labels)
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

    // Separate fresh fixtures keep the request ordinal, verified K and clock
    // identical. Each receipt must also match its own current request Symbol.
    function checkEpoch(n,epoch,labels) {
      const peer = n==='A'?'B':'A', untouched = current(peer), source = f[n]
      const match = mode.startsWith('epochMatch')
      assert.equal(epoch,match ? 2 : 1)
      clock.now++
      const accept = entry.pages[n].begin()
      labels[n] = 'Awaiting snapshot'
      assert.deepEqual(counts(),n==='A'?[7,6]:[6,7])
      inspect('current request 2',labels)
      const receipt = source.attest(observation('H2'),{epoch})
      assert.equal(renewed[n].epoch,2)
      assert.equal(renewed[n].signal.aborted,false)
      assert.equal(source.authority.localCoverage().signal,renewed[n].signal)
      assert.deepEqual({...source.session},{subject:'synthetic-viewer',epoch:2,scope:'SIMULATOR/A',
        role:'VIEWER',permission:'account:read',allowed:true,expires:60010,clearBound:1})
      assert.deepEqual(source.ticket(receipt),{ticket:2,request:2,epoch,k:42})
      assert.deepEqual(receipt,observation('H2'))
      assert.deepEqual(source.inspect(receipt),{current:true,payload:true,epoch,scope:'SIMULATOR/A',
        subject:'synthetic-viewer',previous:41,watermark:42,source:'LOCAL_SIM',stream:'ledger-A',
        full:true,asOf:12,expires:1012})
      assert.deepEqual([source.calls.starts,source.calls.checks,source.calls.deletes],[2,1,[true]])
      accept(receipt)
      assert.equal(source.has(receipt),false)
      assert.deepEqual([source.calls.starts,source.calls.checks,source.calls.deletes],[2,2,[true,true]])
      assert.deepEqual(counts(),n==='A'?[8,6]:[6,8])
      assert.equal(current(peer),untouched)
      assert.deepEqual([f[peer].calls.starts,f[peer].calls.checks,f[peer].calls.deletes,due[peer]],[1,1,[true],[1009]])
      if (match) tickets[n] = source.ticket(receipt)
      labels[n] = match ? full : rejected
      assert.deepEqual(due[n],match ? [1009,1011] : [1009])
      inspect('receipt epoch '+epoch,labels)
    }

    function rebuildBoundary() {
      const late = mode.startsWith('late')
      const freeze = freezes[mode]
      const first = freeze?.[0] ?? (late ? mode.at(-1) : ['pagehide','showFirst'].includes(mode) ? 'B' : 'A')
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
      function lifecycle(event) {
        if (event==='visibleOnly') { doc.visibilityState = 'visible'; return }
        if (event==='visible' || event==='hidden') return visibility(event)
        if (event==='pageshow') return show()
        const target = event==='pagehide' ? window : doc
        target.dispatchEvent(new Event(event))
        step(event,lost)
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
      } else if (freeze) {
        for (const event of freeze[1]) {
          lifecycle(event)
          blocked('before loss '+event)
        }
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
      } else if (freeze) {
        blocked('rebuilt while frozen')
        for (const [i,event] of freeze[2].entries()) {
          lifecycle(event)
          if (i+1<freeze[2].length) blocked('partial restore '+event)
        }
        assert.equal(doc.visibilityState,'visible')
        for (const n of names) assert.equal(f[n].calls.starts,1)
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
