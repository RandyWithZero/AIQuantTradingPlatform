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
      for (const target of ['account','market','sources']) {
        for (const mode of ['session','snapshot','gap','revoke','history','background','timer',
          'valid','session-valid','snapshot-valid','session-equal','snapshot-equal']) {
          check(locale,target,mode)
        }
      }
    }
  } finally {
    globalThis.fetch = originalFetch
    if (originalDocument === undefined) delete globalThis.document
    else globalThis.document = originalDocument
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
      startCheck() { reads++; return f.authority.startCheck() },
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
    const delayed = ['session','snapshot','gap'].includes(mode) || mode.endsWith('-equal')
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
