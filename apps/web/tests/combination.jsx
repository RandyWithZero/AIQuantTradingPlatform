import {locateSection} from '../src/Navigation.tsx'
import {pageLanguage,preferenceKey} from '../src/locale.ts'
// SSR checks on the last commit only. Never poll the reader to force a clear.
import assert from 'node:assert/strict'
import {accountPage} from '../src/page.ts'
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
      let view,guard
      const page=accountPage((state,before)=>{
        view=project(markup(state,selected.preference.locale,before))
        guard=before
      })
      assert.equal(page.begin(),undefined)
      assert.equal(selected.preference.unavailable,mode==='read error')
      for(const lang of [initial,initial==='en'?'zh-CN':'en',initial]){
        if(lang!==selected.preference.locale) selected.select(lang)
        assert.equal(doc.documentElement.lang,lang)
        assert.equal(doc.title,messages(lang)('QuantLab · Offline account sample'))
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
  sample(markup,project)
  function open(clock,locale) {
    const f = recoveryFixture(clock)
    let guardPage, view, commits = 0, deadline, schedules = 0, lastLabel
    const page = accountPage((state,guard)=>{
      guardPage=guard
      const output = markup(state,locale,guard)
      lastLabel = state.label
      view = {...project(output),locale,rows:marketRows(output)}
      view.values = view.books.length
      commits++
    },{...f.authority,schedule(delay){
      deadline = clock.now+delay
      schedules++
      return ()=>{}
    }})
    return {
      f,page,get view(){return view},
      visit:(target,check)=>visit(target,guardPage,check),
      stats:()=>[commits,f.calls.starts,f.watermark(),deadline,schedules],
      toggle(){
        locale = locale==='en'?'zh-CN':'en'
        page.repaint()
      },
      show(id='H2') {
        const accept = page.begin()
        accept(f.attest(observation(id)))
        snapshot(id,locale,view)
      },
      expect(show) {
        if (show) snapshot('H2',locale,view)
        else cleared('empty',locale,lastLabel,view)
      },
    }
  }
  for (const locale of ['zh-CN','en']) {
    const other = locale==='en'?'zh-CN':'en'
    // L02 is a separate, non-authorizing presentation reader.
    const reader = createReader()
    const view = () => project(markup(reader.current(),locale,()=>{}))
    reader.begin()(observation('P1'))
    const t = messages(locale)
    assert.equal(view().status,t('Snapshot age unknown'))
    snapshot('P1',locale,view,'Snapshot age unknown')
    reader.disconnect()
    cleared('offline',locale,'Stale · Read interrupted',view())
    for (let i=0;i<2;i++) {
      reader.begin()(observation('P1'))
      cleared('replay',locale,'Stale · New snapshot unverified',view())
    }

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
        for (const target of ['account','market','sources']) here.visit(target,inspect)
      }
    }
    for (const reason of ['offline','revoke']) for (const first of ['A','B']) {
      const second = first==='A'?'B':'A'
      for (const [mode,reverse] of [['D',false],['D',true],['S',false],['local',false]]) {
        const clock = {now:10}
        const pages = {A:open(clock,locale),B:open(clock,other)}
        const key = [mode,locale==='en'?'E':'Z',reason,first].join('-')
        const early = pages[first], late = pages[second]
        // An external test premise, independent of either reader's local state.
        const loss = {scope:mode==='local'?first:'global',at:11,reason}
        function record(step,showEarly,showLate) {
          early.expect(showEarly)
          late.expect(showLate)
          const bothBlank = Object.values(pages).every(p=>!p.view.values && !p.view.alerts.length)
          const verdict = loss.scope!=='global'?'N/A':bothBlank?'MATCH':'FAIL'
          assert.equal(verdict,mode==='local'?'N/A':showLate?'FAIL':'MATCH')
          for (const [name,p] of Object.entries(pages)) {
            assert.equal(p.f.watermark(),41)
            const {values,alerts,locale} = p.view
            console.log(JSON.stringify({key,step,name,locale,commits:p.stats()[0],values,
              warning:alerts.length,verified:41,shown:values?41:null,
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
          const firstRead = reverse ? late : early
          const secondRead = firstRead===early ? late : early
          for (const p of [early,late]) {
            Object.assign(p.f.session,{epoch:2,allowed:true})
            p.expect(false)
          }
          clock.now++
          firstRead.show()
          secondRead.expect(false)
          clock.now++
          secondRead.show()
          for (const p of [early,late]) {
            p.expect(true)
            assert.equal(p.f.watermark(),42)
          }
        }
      }
    }
  }
}
