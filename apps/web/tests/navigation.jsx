import assert from 'node:assert/strict'
import {locateSection} from '../src/Navigation.tsx'
import {accountPage, bindPage} from '../src/page.ts'
import {observation} from './account-cases.mjs'
import {recoveryFixture} from './recovery-fixture.mjs'
import {snapshot, cleared} from './screen.mjs'

// Synthetic document sinks inspect the latest synchronous React output at
// each operation. No animation callback, browser or physical frame is implied.
export function checkNavigation(markup, project) {
  const originalDocument = globalThis.document
  const originalFetch = globalThis.fetch
  let requests = 0
  globalThis.fetch = () => { requests++; throw Error('unexpected fetch') }
  try {
    for (const locale of ['zh-CN','en']) {
      for (const cause of ['revoke','abort','expiry','suspend','navigate','language']) {
        cancelThrows(locale,cause)
      }
      for (const target of ['account','market','sources']) {
        for (const mode of ['session','snapshot','gap','revoke','history','background','timer',
          'valid','session-valid','snapshot-valid','session-equal','snapshot-equal']) {
          check(locale,target,mode)
        }
        for (const limit of ['session','snapshot','extended']) {
          for (const step of [17,18,20,'alarm']) {
            boundary(locale,target,limit,step,'locate')
            if (target==='account') boundary(locale,target,limit,step,'language')
          }
        }
      }
    }
  } finally {
    globalThis.fetch = originalFetch
    if (originalDocument === undefined) delete globalThis.document
    else globalThis.document = originalDocument
  }

  // P02/N01/N02: registration succeeds, only the returned cleanup throws.
  function cancelThrows(initial,cause) {
    const f=recoveryFixture({now:10})
    const error=new Error('synthetic cancel failure')
    const trace=[]
    let guard,view,alarm,locale=initial,shown
    const page=accountPage((state,before,origin)=>{
      guard=before
      view=project(markup(state,locale,guard))
      shown=f.binding(state,origin)
      trace.push(state.snapshot?'show':'blank')
    },{...f.authority,schedule(delay,fire){
      alarm=fire
      return ()=>{trace.push('cancel');throw error}
    }})
    const done=page.begin()
    const body=f.attest(observation('H2'))
    done(body)
    snapshot('H2',initial,view)
    assert.equal(shown,f.ticket(body))
    assert.equal(page.cancellationFailure,undefined)
    trace.length=0
    const delayed=['navigate','language'].includes(cause)
    const label=delayed?'Stale · Read no longer verified':
      cause==='revoke'?'Read denied':'Stale · Read interrupted'
    const empty=()=>{
      cleared(cause,locale,label,view)
      assert.equal(shown,null)
      assert.equal(page.cancellationFailure?.cause,error)
    }
    function toggle(){
      locale=locale==='en'?'zh-CN':'en'
      page.repaint()
      empty()
    }
    if (delayed || cause==='expiry') f.clock.now=1009
    if (cause==='abort') f.abortOnly()
    else if (cause==='expiry') alarm()
    else if (cause==='navigate') guard()
    else if (cause==='language') toggle()
    else page.clear(cause)
    empty()
    assert.deepEqual(trace,['blank','cancel'])
    alarm()
    done(body)
    empty()
    globalThis.document={getElementById(){
      empty()
      return {focus:empty,scrollIntoView:empty}
    }}
    locateSection('account',guard,empty)
    assert.deepEqual(trace,['blank','cancel'])
    toggle()
    toggle()
    assert.equal(page.begin(),undefined)
    assert.deepEqual(trace,['blank','cancel','blank','blank'])
    assert.deepEqual([f.calls.starts,f.calls.checks,f.calls.deletes,f.watermark(),requests],[1,1,[true],41,0])
    console.log('cancel failure',{initial,cause,trace,label,shown,requests,error:error.message})
  }

  // N02. No timer fires before the interaction except in the explicit alarm arm.
  function boundary(initial,target,limit,step,action) {
    const f = recoveryFixture({now:10})
    Object.assign(f.session,{clearBound:2,expires:limit==='snapshot'?150:20})
    let locale=initial, guard, view, due, alarm, arms=0, cancels=0, binding
    const trace=[]
    const page=accountPage((state,beforeNavigate,origin)=>{
      binding=f.binding(state,origin)
      guard=beforeNavigate
      view=project(markup(state,locale,guard))
      trace.push(state.snapshot?'show':'clear')
    },{...f.authority,schedule(delay,fire){
      arms++
      due=f.clock.now+delay
      alarm=fire
      return ()=>{cancels++}
    }})
    const finish=page.begin()
    finish(f.attest(observation('H2'),{expires:limit==='snapshot'?20:150}))
    if(limit==='extended') f.session.expires=100
    assert.equal(due,18)
    f.clock.now=step==='alarm'?18:step
    snapshot('H2',locale,view)
    trace.length=0
    const valid=step===17
    const fired=step==='alarm'
    if (fired) alarm()
    function inspect() {
      if(valid) snapshot('H2',locale,view)
      else cleared('N02',locale,fired?'Stale · Read interrupted':'Stale · Read no longer verified',view)
    }
    if (fired) inspect()
    if (action==='locate') {
      const observe=name=>{inspect();trace.push(name)}
      globalThis.document={getElementById(id){
        assert.equal(id,target)
        observe('lookup')
        return {focus:()=>observe('focus'),scrollIntoView:()=>observe('scroll')}
      }}
      locateSection(target,()=>{trace.push('check');guard()},()=>observe('select'))
      assert.deepEqual(trace,[...(fired?['clear']:[]),'check',...(fired||valid?[]:['clear']),
        'lookup','select','focus','scroll'])
    } else {
      locale=initial==='en'?'zh-CN':'en'
      page.repaint()
      inspect()
      assert.deepEqual(trace,[...(fired?['clear']:[]),valid?'show':'clear'])
    }
    assert.deepEqual([f.calls.starts,f.calls.checks,f.watermark(),arms,due,cancels,requests],
      [1,1,41,1,18,Number(!valid),0])
    assert.equal(binding===null?null:binding.k,valid?41:null)
    console.log('N02',{initial,locale,target,limit,step,action,trace,due,requests,binding})
  }

  function check(locale, target, mode) {
    const f = recoveryFixture()
    const win = new EventTarget()
    const doc = Object.assign(new EventTarget(),{visibilityState:'visible'})
    const events = []
    let view, guard, alarm, due
    let reads = 0, arms = 0, cancellations = 0
    const page = accountPage((state, beforeNavigate) => {
      guard = beforeNavigate
      view = project(markup(state,locale,guard))
      events.push(state.snapshot ? 'show' : 'clear')
    }, {
      ...f.authority,
      startCheck(proof) { reads++; return f.authority.startCheck(proof) },
      schedule(delay, fire) {
        arms++
        due = f.clock.now + delay
        alarm = fire
        return () => { cancellations++ }
      },
    })
    bindPage(page,win,doc)
    if (mode.startsWith('session')) f.session.expires = f.clock.now + 500
    const finish = page.begin()
    finish(f.attest(observation('H2')))
    const deadline = Math.min(f.session.expires,f.clock.now+1000)
    const cutoff = deadline - f.session.clearBound
    assert.equal(due,cutoff)
    snapshot('H2',locale,view)
    const valid = mode === 'valid' || mode.endsWith('-valid')
    const delayed = ['session','snapshot'].includes(mode) || mode.endsWith('-equal')
    let label = 'Stale · Read interrupted'
    if (mode === 'revoke') {
      page.clear('revoke')
      label = 'Read denied'
    } else if (mode === 'history') win.dispatchEvent(new Event('pagehide'))
    else if (mode === 'background') {
      doc.visibilityState = 'hidden'
      doc.dispatchEvent(new Event('visibilitychange'))
    } else if (mode === 'gap') f.session.allowed = false
    else if (mode.endsWith('-equal')) f.clock.now = deadline
    else if (mode !== 'valid') {
      f.clock.now = cutoff - (valid ? 1 : 0)
      if (mode === 'timer') alarm()
    }
    if (delayed) label = 'Stale · Read no longer verified'
    if (delayed || valid) snapshot('H2',locale,view)
    else cleared(mode,locale,label,view)

    assert.deepEqual(events.slice(3), delayed || valid ? [] : ['clear'])
    events.length = 0
    function observe(step) {
      events.push(step)
      if (valid) snapshot('H2',locale,view)
      else cleared(mode,locale,label,view)
    }
    globalThis.document = {
      getElementById(id) {
        assert.equal(id,target)
        observe('lookup')
        return {
          focus(opts) { assert.deepEqual(opts,{preventScroll:true}); observe('focus') },
          scrollIntoView(opts) { assert.deepEqual(opts,{block:'start'}); observe('scroll') },
        }
      },
    }
    locateSection(target,() => { events.push('check'); guard() },() => observe('select'))
    assert.deepEqual(events,['check',...(delayed ? ['clear'] : []),'lookup','select','focus','scroll'])
    assert.deepEqual([reads,arms,requests,due,cancellations],[1,1,0,cutoff,valid ? 0 : 1])
    const result = {locale,target,mode,events:[...events],valid,now:f.clock.now,cutoff,deadline,
      readsAdded:reads-1,armsAdded:arms-1,requests}
    if (mode==='gap' || mode==='revoke') {
      for (const next of [locale==='en'?'zh-CN':'en',locale]) {
        locale=next
        page.repaint()
        cleared(mode,next,label,view)
        assert.deepEqual([reads,arms,requests,due,f.watermark()],[1,1,0,cutoff,41])
      }
    }
    // Navigation cannot postpone the original independent alarm or revive
    // an invalidated grant when the delayed callback eventually arrives.
    events.length = 0
    f.clock.now = Math.max(cutoff,f.clock.now)
    f.session.allowed = true
    alarm()
    assert.deepEqual(events,valid ? ['clear'] : [])
    cleared(mode,locale,valid ? 'Stale · Read interrupted' : label,view)
    assert.equal(cancellations,1)
    console.log(JSON.stringify(result))
  }
}
