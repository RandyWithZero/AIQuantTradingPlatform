import {locateSection} from '../src/Navigation.tsx'
import {pageLanguage,preferenceKey} from '../src/locale.ts'
// SSR checks on the last commit only. Never poll the reader to force a clear.
import assert from 'node:assert/strict'
import {accountPage,accountPair} from '../src/page.ts'
import {createReader} from '../src/status.ts'
import {recoveryFixture} from './recovery-fixture.mjs'
import {observation} from './account-cases.mjs'
import {checkRows} from './s07-evidence.mjs'
import {snapshot,cleared} from './screen.mjs'
import {messages} from './messages.mjs'

function marketRows(output) {
  return [...output.matchAll(/<article aria-label="([^"]+)">(.*?)<\/article>/g)].map(([,name,row])=>{
    const unit = row.match(/<small>([^<]+)<\/small>/)[1]
    const fields = [...row.matchAll(/<span[^>]*><em>[^<]+<\/em>(.*?)<\/span>/g)]
    return [name,unit,...fields.map(m=>m[1].replace(/<[^>]*>/g,''))]
  })
}

// Only synthetic sinks. Count the calls and inspect the last committed markup.
function visit(target,guard,check) {
  const previous=globalThis.document
  let count=0
  function inspect(){check();count++}
  try {
    globalThis.document={getElementById(id){
      assert.equal(id,target)
      inspect()
      return {focus:inspect,scrollIntoView:inspect}
    }}
    locateSection(target,guard,inspect)
    assert.equal(count,4)
  } finally {
    if(previous===undefined) delete globalThis.document
    else globalThis.document=previous
  }
}

function sample(markup,project) {
  const previous=[globalThis.window,globalThis.document]
  try {
    for(const mode of ['missing','invalid','read error','saved','write error','discard']) {
      let stored=mode==='invalid'?'bad':mode==='saved'?'en':null
      globalThis.window={localStorage:{
        getItem(key){
          assert.equal(key,preferenceKey)
          if(mode==='read error') throw Error(mode)
          return stored
        },
        setItem(key,value){
          assert.equal(key,preferenceKey)
          if(mode==='write error') throw Error(mode)
          if(mode!=='discard') stored=value
        },
      }}
      const doc=globalThis.document={documentElement:{}}
      const initial=mode==='saved'?'en':'zh-CN'
      const selected=pageLanguage(()=>page.repaint())
      let view,guard,output
      const page=accountPage((state,before)=>{
        output=markup(state,selected.preference.locale,before,selected.preference.unavailable)
        view=project(output)
        guard=before
      })
      assert.equal(page.begin(),undefined)
      assert.equal(selected.preference.unavailable,mode==='read error')
      for(const [stage,lang] of [initial,initial==='en'?'zh-CN':'en',initial].entries()){
        if(lang!==selected.preference.locale) selected.select(lang)
        assert.equal(doc.documentElement.lang,lang)
        assert.equal(doc.title,messages(lang)('QuantLab · Offline account sample'))
        const unavailable=mode==='read error'||(stage>0&&['write error','discard'].includes(mode))
        const pressed=[...output.matchAll(/<button [^>]*lang="([^"]+)"[^>]*aria-pressed="([^"]+)"/g)]
        assert.deepEqual(pressed.map(m=>m.slice(1)),['zh-CN','en'].map(l=>[l,String(lang===l)]))
        assert.equal(view.text.includes(messages(lang)('Language preference cannot be saved')),unavailable)
        console.log('L01',{mode,lang,stage,unavailable})
        if(lang!==initial) {
          const failed=['read error','write error','discard'].includes(mode)
          assert.equal(selected.preference.unavailable,failed)
          assert.equal(pageLanguage(()=>{}).preference.locale,failed?'zh-CN':lang)
        }
        const check=()=>assert.deepEqual([view.books,view.alerts],[[],[]])
        for(const id of ['market','account','sources']) visit(id,guard,check)
        page.clear('offline')
        page.clear('restore')
        check()
        assert.equal(page.begin(),undefined)
      }
    }
  } finally {
    for (const [i,key] of ['window','document'].entries()) {
      if (previous[i]===undefined) delete globalThis[key]
      else globalThis[key]=previous[i]
    }
  }
}

export function checkCombination(markup,project) {
  const original=globalThis.fetch
  let requests=0
  globalThis.fetch=()=>{requests++; throw Error('unexpected fetch')}
  try {
    run(markup,project,()=>requests)
    assert.equal(requests,0)
  } finally {
    globalThis.fetch=original
  }
}

function run(markup,project,requests) {
  sample(markup,project)
  const interrupted='Stale · Read interrupted'
  function open(clock,locale,make=accountPage,f=recoveryFixture(clock)) {
    const history = []
    let guardPage, view, deadline, schedules = 0, binding
    const page = make((state,guard,origin)=>{
      guardPage=guard
      const output = markup(state,locale,guard)
      binding=f.binding(state,origin)
      view = {...project(output),locale,rows:marketRows(output)}
      view.values = view.books.length
      history.push({view,binding})
    },{...f.authority,schedule(delay){
      deadline = clock.now+delay
      schedules++
      return ()=>{}
    }})
    return {
      f,page,history,get view(){return view},
      visit:(target,check)=>visit(target,guardPage,check),
      stats:()=>[history.length,f.calls.starts,f.watermark(),deadline,schedules,requests(),binding],
      get binding(){return binding},
      toggle(){
        locale = locale==='en'?'zh-CN':'en'
        page.repaint()
      },
      show(id='H2') {
        const before=[f.calls.starts,f.calls.checks,f.calls.deletes.length]
        const accept = page.begin()
        const receipt=f.attest(observation(id))
        assert.equal(f.has(receipt),true)
        accept(receipt)
        const delta=[f.calls.starts,f.calls.checks,f.calls.deletes.length].map((n,i)=>n-before[i])
        assert.deepEqual(delta,[1,1,1])
        assert.equal(f.calls.deletes.at(-1),true)
        assert.equal(f.has(receipt),false)
        assert.equal(binding,f.ticket(receipt))
        snapshot(id,locale,view)
      },
      expect(show,label=interrupted) {
        if (show) snapshot('H2',locale,view)
        else cleared('empty',locale,label,view)
      },
    }
  }
  function pairedLoss(locale,other,reason,first,second,scope,followUp) {
    const key = ['S',locale==='en'?'E':'Z',reason,first].join('-')
    const runId = [key,scope,followUp].filter(Boolean).join('/')
    const clock = {now:10}
    const a = recoveryFixture(clock), b = recoveryFixture(clock)
    const epoch = ['local7','oldEpoch','wrongSignal','throws'].includes(scope) ? 7 : 1
    if (epoch !== 1) for (const f of [a,b]) f.session.epoch = epoch
    const owners = {A:a.authority.localCoverage(),B:b.authority.localCoverage()}
    assert.notEqual(owners.A.signal,owners.B.signal)
    const local = new WeakMap()
    const localId = Symbol('local loss')
    const registryHits = []
    const judgments = []
    const missing = scope==='unproven'
    const noticeOnly = scope==='noticeOnly'
    const pair = accountPair(missing ? undefined : {...owners,localOnly:(lost,event)=>{
      judgments.push([lost.signal===owners[first].signal,lost.epoch,event])
      if (scope==='throws') throw Error('scope unavailable')
      // Deliberately keep returning the stale evidence on a same-kind event.
      if (local.get(lost.signal)===lost.epoch && (event==='abort' || event===reason)) {
        registryHits.push(event)
        return localId
      }
    }})
    const pages = {A:open(clock,locale,pair.A,a),B:open(clock,other,pair.B,b)}
    const early = pages[first], late = pages[second]
    const keep = scope==='local' || scope==='local7'
    const explicit = reason==='revoke'?'Read denied':interrupted
    const empty = {A:'empty',B:'empty'}
    const expected = keep ? {...empty,[second]:'H2'} : empty
    const commits = p=>p.stats()[0]
    function samplePair(step,shown,earlyLabel,lateLabel=interrupted) {
      for (const [name,p] of Object.entries(pages)) {
        const visible = shown[name]==='H2'
        const {starts,checks,deletes} = p.f.calls
        const {values,alerts,locale} = p.view
        const signalLost = owners[name].signal.aborted
        console.log(JSON.stringify({key,runId,step,now:clock.now,name,locale,status:p.view.status,registryHits,
          epoch,judgments,signalLost,allowed:p.f.session.allowed,commits:commits(p),values,warning:alerts.length,
          binding:p.binding,verified:p.f.watermark(),starts,checks,deletes,requests:requests(),physical:'BLOCKED'}))
        p.expect(visible,p===early?earlyLabel:lateLabel)
        assert.deepEqual(p.binding,visible?{epoch,k:41,ticket:1,request:1}:null)
        assert.equal(p.f.watermark(),missing?40:41)
        assert.deepEqual([starts,checks,deletes],missing?[0,0,[]]:[1,1,[true]])
        assert.equal(requests(),0)
      }
      checkRows([pages.A.view,pages.B.view],shown)
    }
    function single(p,action,step,shown,earlyLabel,lateLabel) {
      const peer = p===early ? late : early
      const start = commits(p), previous = peer.stats(), previousView = peer.view
      action()
      // The following screen oracle must inspect the sole new commit.
      assert.equal(commits(p),start+1,step)
      assert.equal(p.history[start].view,p.view,step)
      assert.equal(p.history[start].binding,p.binding,step)
      assert.deepEqual(peer.stats(),previous,step)
      assert.equal(peer.view,previousView,step)
      samplePair(step,shown,earlyLabel,lateLabel)
    }
    function switches() {
      for (const p of [early,late]) {
        const original = p.view.locale
        for (const next of [original==='en'?'zh-CN':'en',original]) {
          const step = ['switch',p===early?first:second,next].join('/')
          if (missing) single(p,p.toggle,step,empty,'No snapshot','No snapshot')
          else single(p,p.toggle,step,expected,explicit)
          assert.equal(p.view.locale,next)
        }
      }
    }
    assert.deepEqual([commits(early),commits(late)],[1,1])
    if (missing) {
      samplePair('first commit',empty,'No snapshot','No snapshot')
      for (const p of [early,late]) assert.equal(p.page.begin(),undefined)
      assert.deepEqual([commits(early),commits(late)],[1,1])
      switches()
      return
    }
    early.show()
    late.show()
    samplePair('before loss',{A:'H2',B:'H2'})
    const before = [commits(early),commits(late)]
    const peerTicket = late.binding
    clock.now++
    // Only the local control has positive scope evidence for this exact event.
    if (keep) local.set(owners[first].signal,epoch)
    if (scope==='oldEpoch') local.set(owners[first].signal,1)
    if (scope==='wrongSignal') local.set(owners[second].signal,epoch)
    // No peer input, polling, navigation or repaint before either observation.
    function pending(step,label,extra) {
      samplePair(step,expected,label)
      assert.equal(owners[first].signal.aborted,!noticeOnly)
      assert.equal(early.f.session.allowed,noticeOnly)
      assert.equal(owners[second].signal.aborted,false)
      assert.equal(late.f.session.allowed,true)
      assert.equal(commits(early),before[0]+1+extra)
      assert.equal(commits(late),before[1]+Number(!keep))
      if (keep) assert.equal(late.binding,peerTicket)
    }
    if (noticeOnly) {
      // The only input at t11 is the early page's real public clear method.
      samplePair('before explicit clear',{A:'H2',B:'H2'})
    } else {
      early.f.session.allowed = false
      pending('before explicit clear',interrupted,0)
      assert.deepEqual(judgments,[[true,epoch,'abort']])
    }
    if (followUp!=='beforePair') {
      early.page.clear(reason,undefined,keep?localId:undefined)
      pending('after early clear',explicit,noticeOnly?0:1)
      if (noticeOnly) assert.deepEqual(judgments,[])
      if (keep) assert.deepEqual(judgments,[[true,epoch,'abort'],[true,epoch,reason]])
    }
    if (followUp) {
      // Same owner, epoch and kind. No switch, peer notice or fixture cleanup.
      clock.now++
      const start = [commits(early),commits(late)]
      assert.equal(local.get(owners[first].signal),epoch)
      assert.equal(late.binding,peerTicket)
      if (followUp==='missing') early.page.clear(reason)
      else early.page.clear(reason,undefined,followUp==='replay'?localId:Symbol('new loss'))
      samplePair('new loss returned',empty,explicit)
      for (const [i,p] of [early,late].entries()) {
        assert.equal(commits(p),start[i]+1)
        assert.equal(p.history[start[i]].view,p.view)
        assert.equal(p.history[start[i]].binding,null)
      }
      assert.equal(owners[first].signal.aborted,true)
      assert.equal(owners[second].signal.aborted,false)
      assert.equal(early.f.session.epoch,epoch)
      assert.equal(late.f.session.allowed,true)
      assert.equal(local.get(owners[first].signal),epoch)
      assert.deepEqual(judgments.at(-1),[true,epoch,reason])
      assert.deepEqual(registryHits,followUp==='beforePair'?['abort',reason]:['abort',reason,reason])
      return
    }
    switches()
    assert.equal(owners[second].signal.aborted,false)
    if (keep) {
      assert.equal(late.binding,peerTicket)
      return
    }
    const steady = [early.stats(),late.stats()]
    assert.equal(late.page.begin(),undefined)
    if (!noticeOnly) late.f.abortOnly()
    assert.equal(owners[second].signal.aborted,!noticeOnly)
    assert.deepEqual([early.stats(),late.stats()],steady)
    clock.now++
    samplePair('before late clear',empty,explicit)
    single(late,()=>late.page.clear(reason),'after late clear',empty,explicit,explicit)
    if (noticeOnly) for (const owner of Object.values(owners)) assert.equal(owner.signal.aborted,false)
  }
  for (const locale of ['zh-CN','en']) {
    const other = locale==='en'?'zh-CN':'en'
    // L02 is a separate, non-authorizing presentation reader.
    const reader = createReader()
    const view = () => project(markup(reader.current(),locale,()=>{}))
    reader.begin()(observation('P1'))
    const t = messages(locale)
    const initial=view()
    assert.equal(initial.status,t('Snapshot age unknown'))
    snapshot('P1',locale,initial,'Snapshot age unknown')
    reader.disconnect()
    cleared('offline',locale,'Stale · Read interrupted',view())
    for (let i=0;i<2;i++) {
      reader.begin()(observation('P1'))
      cleared('replay',locale,'Stale · New snapshot unverified',view())
    }

    console.log('L02',locale,'initial, offline, both replays reached')
    // L03/L06: actual localized markup on both pages and independent row mutations.
    for (const visible of [false,true]) {
      const pair = [open({now:10},locale),open({now:10},other)]
      if (visible) pair.forEach(p=>p.show())
      const expected = visible ? {A:'H2',B:'H2'} : {A:'empty',B:'empty'}
      const observations = pair.map(p=>p.view)
      checkRows(observations,expected)
      for (const i of [0,1]) {
        for (let row=0;row<4;row++) {
          for (const [field,bad] of [[0,'SYNTH'],[1,'EUR'],[1,'lots'],[2,'Expired'],[3,'Pass'],[4,'Enabled']]) {
            const copy = structuredClone(observations)
            const cells = copy[i].rows[row]
            cells[field] = field!==1 ? bad : bad==='EUR' ? cells[1].replace(/USD|HKD/,bad) : cells[1].split(' · ')[0]+' · lots'
            assert.throws(()=>checkRows(copy,expected),assert.AssertionError)
            console.log('L06 rejected',observations[i].locale,i,row,field,bad)
          }
        }
        if (!visible) for (const residue of ['4 股','4 shares','暂挂原因','Hold reason','NEEDS_REVIEW']) {
          const copy = structuredClone(observations)
          copy[i].text += residue
          assert.throws(()=>checkRows(copy,expected),assert.AssertionError)
        }
      }
    }
    console.log('L06',locale,'four rows and residue checked')
    for (const id of ['H2','P2']) {
      const here = open({now:10},locale), peer = open({now:10},other)
      if (id==='P2') here.f.session.role = 'AUDITOR'
      here.show(id)
      peer.show()
      const before = here.stats().slice(1), still = peer.stats(), original = peer.view
      for (const next of [locale,other,locale]) {
        if(here.view.locale!==next) here.toggle()
        const inspect=()=>{
          snapshot(id,next,here.view)
          assert.deepEqual(here.stats().slice(1),before)
          assert.deepEqual(peer.stats(),still)
          assert.equal(peer.view,original)
        }
        inspect()
        assert.equal(requests(),0)
        console.log('L03',{locale,next,id,binding:here.binding,requests:requests()})
        for (const target of ['account','market','sources']) here.visit(target,inspect)
      }
    }
    for (const reason of ['offline','revoke']) for (const first of ['A','B']) {
      const second = first==='A'?'B':'A'
      // Preserve the independent-reader S failure below as a separate control.
      for (const scope of ['global','local','unproven','noticeOnly','local7','oldEpoch','wrongSignal','throws'])
        pairedLoss(locale,other,reason,first,second,scope)
      for (const followUp of ['missing','different','replay','beforePair'])
        pairedLoss(locale,other,reason,first,second,'local7',followUp)
      for (const [mode,reverse] of [['D',false],['D',true],['S',false],['local',false]]) {
        const clock = {now:10}
        const pages = {A:open(clock,locale),B:open(clock,other)}
        const key = [mode,locale==='en'?'E':'Z',reason,first].join('-')
        const early = pages[first], late = pages[second]
        const order=reverse?[second,first]:[first,second]
        const runId=mode==='D'?key+'/'+order.join('>'):key
        const explicit=reason==='revoke'?'Read denied':interrupted
        // An external test premise, independent of either reader's local state.
        const loss = {scope:mode==='local'?first:'global',at:11,reason}
        function record(step,showEarly,showLate) {
          early.expect(showEarly,step==='before explicit clear'?interrupted:explicit)
          late.expect(showLate,step==='after late clear'?explicit:interrupted)
          const bothBlank = Object.values(pages).every(p=>!p.view.values && !p.view.alerts.length)
          const verdict = loss.scope!=='global'?'N/A':bothBlank?'MATCH':'FAIL'
          assert.equal(verdict,mode==='local'?'N/A':showLate?'FAIL':'MATCH')
          for (const [name,p] of Object.entries(pages)) {
            assert.equal(p.f.watermark(),41)
            const {values,alerts,locale} = p.view
            assert.equal(p.binding===null?null:p.binding.k,(p===early?showEarly:showLate)?41:null)
            console.log(JSON.stringify({key,runId,step,name,locale,commits:p.stats()[0],values,
              warning:alerts.length,verified:p.f.watermark(),binding:p.binding,
              loss,globalClear:verdict,physical:'BLOCKED'}))
          }
        }
        early.show()
        late.show()
        clock.now++
        assert.equal(clock.now,loss.at)
        early.f.session.allowed = false
        if (mode==='D') late.f.session.allowed = false
        record('before explicit clear',false,mode!=='D')
        early.page.clear(reason)
        record('after early clear',false,mode!=='D')
        if (mode==='local') {
          assert.equal(late.f.session.allowed,true)
          assert.equal(late.f.authority.coverage().signal.aborted,false)
          continue
        }
        // S preserves the first global safety failure before late local withdrawal.
        if (mode==='S') late.f.abortOnly()
        clock.now++
        record('before late clear',false,false)
        late.page.clear(reason)
        record('after late clear',false,false)
        if (mode==='D') {
          for (const p of [early,late]) Object.assign(p.f.session,{epoch:2,allowed:true})
          for (let stage=0;stage<=2;stage++) {
            if (stage) {
              clock.now++
              pages[order[stage-1]].show()
            }
            for(const [name,p] of Object.entries(pages)) {
              const restored=order.indexOf(name)<stage
              p.expect(restored,explicit)
              assert.equal(p.f.watermark(),restored?42:41)
              const count=restored?2:1
              const {starts,checks,deletes}=p.f.calls
              assert.deepEqual([starts,checks,deletes],[count,count,Array(count).fill(true)])
              assert.deepEqual(p.binding,restored?{epoch:2,k:42,ticket:2,request:2}:null)
              console.log(JSON.stringify({key,runId,stage,now:clock.now,name,locale:p.view.locale,
                starts,checks,deletes,binding:p.binding,verified:p.f.watermark(),
                values:p.view.values,warning:p.view.alerts.length,physical:'BLOCKED'}))
            }
          }
        }
      }
    }
  }
}
