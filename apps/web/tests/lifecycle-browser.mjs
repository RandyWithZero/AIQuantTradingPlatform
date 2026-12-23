import assert from 'node:assert/strict'
import {observation} from './account-cases.mjs'

// Sample the DOM on adjacent animation callbacks. Neither a callback timestamp
// nor a screenshot timestamps the actual composited frame seen by the user.
async function transition(page, scenario) {
  const trace = await page.evaluate(async scenario => {
    const sample = () => ({
      utc:Date.now(), monotonic:performance.now(),
      values:!!document.querySelector('[aria-label="Account values"]'),
      review:document.querySelector('[role="alert"]')?.textContent.includes('NEEDS_REVIEW') ?? false,
    })
    const frame = () => new Promise(resolve => requestAnimationFrame(() => resolve(sample())))
    const before = await frame()
    if (!before.values || !before.review) throw new Error(scenario+' missing initial H2')
    let lastPopulated = before
    let firstEmpty, restored, firstAfterRestore, gap, gapAt, noticeAt
    if (scenario.startsWith('short-')) {
      // No read, visibility event or explicit revalidation while the timer runs.
      for (;;) {
        const next = await frame()
        if (!next.values) { firstEmpty = next; break }
        if (next.monotonic-before.monotonic > 5000) throw new Error(scenario+' did not clear')
        lastPopulated = next
      }
    } else if (scenario === 'late-notice') {
      gapAt = Date.now()
      await window.observe({event:'gap'})
      gap = await frame()
      if (gap.values) lastPopulated = gap
      noticeAt = Date.now()
      window.dispatchEvent(new Event('offline'))
      firstEmpty = await frame()
    } else {
      // Synthetic events on the document bound by bindPage. No navigation or
      // reload between the valued frame and the first restored observation.
      if (scenario === 'background') {
        Object.defineProperty(document,'visibilityState',{configurable:true, value:'hidden'})
        document.dispatchEvent(new Event('visibilitychange'))
        document.dispatchEvent(new Event('freeze'))
      } else {
        window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))
      }
      firstEmpty = await frame()
      if (scenario === 'background') {
        delete document.visibilityState
        document.dispatchEvent(new Event('resume'))
        document.dispatchEvent(new Event('visibilitychange'))
      } else {
        window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))
      }
      restored = sample()
      firstAfterRestore = await frame()
    }
    return {before, lastPopulated, firstEmpty, restored, firstAfterRestore, gapAt, gap, noticeAt}
  },scenario)
  return trace
}

// Leave the original P1 delivery pending through suspension and restoration.
// A second read would invalidate its token independently of the lifecycle.
async function checkPendingRead({page, open, send, hidden}, scenario) {
  const key = 'P1-pending-'+scenario
  const stale = 'Stale · Read interrupted'
  await open('synthetic')
  assert.equal(await send(observation('P1'),'defer'),1,key+' begin')
  await hidden(key+' pending','Awaiting snapshot')

  const suspended = await page.evaluate(scenario => {
    const status = () => document.querySelector('[role="status"]').textContent
    if (status() !== 'Awaiting snapshot') throw new Error('P1 no longer pending')
    if (document.visibilityState !== 'visible') throw new Error('Expected a foreground page')
    if (scenario === 'background') {
      Object.defineProperty(document,'visibilityState',{configurable:true, value:'hidden'})
      try {
        document.dispatchEvent(new Event('visibilitychange'))
        return status()
      } finally {
        delete document.visibilityState
        document.dispatchEvent(new Event('visibilitychange'))
      }
    }
    window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))
    const label = status()
    window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))
    return label
  },scenario)
  assert.equal(suspended,stale,key+' suspended')
  assert.equal(await page.evaluate(() => document.visibilityState),'visible',key+' restored')
  await hidden(key+' restored',stale)
  for (const delivery of [1,2]) {
    const step = key+' callback '+delivery
    const commits = await send(null,'late')
    assert.equal(commits,0,step)
    await hidden(step,stale)
    console.log(JSON.stringify({key,delivery,commits,values:false,alert:false,physicalFrames:'UNKNOWN'}))
  }
}

export async function checkLifecycle({page, open, send, hidden, show}) {
  await checkPendingRead({page,open,send,hidden},'background')
  await checkPendingRead({page,open,send,hidden},'history')

  await open('synthetic')
  await send(null,'no-bound')
  await send(observation('H2'),'attested')
  await hidden('missing clear bound','Stale · New snapshot unverified')

  for (const scenario of ['background','history','short-snapshot','short-auth','late-notice']) {
    await open('synthetic')
    await send(observation('P1'),'defer')
    let deadline
    if (scenario.startsWith('short-')) deadline = await send(observation('H2'),scenario)
    else await show('H2')
    const trace = await transition(page,scenario)
    console.log(JSON.stringify({scenario, deadline, ...trace, physicalFrames:'UNKNOWN',
      lateNoticeRisk:trace.gap?.values ? 'Old DOM retained. FAIL if visible at gap' : undefined}))
    for (const frame of [trace.firstEmpty,trace.restored,trace.firstAfterRestore].filter(Boolean)) {
      assert.equal(frame.values,false,scenario)
      assert.equal(frame.review,false,scenario)
    }
    if (scenario.startsWith('short-')) {
      assert.ok(Number.isSafeInteger(deadline))
      assert.ok(trace.lastPopulated.utc < deadline,scenario+' retained values past deadline')
      assert.ok(trace.firstEmpty.utc < deadline,scenario+' no empty DOM observed before cutoff')
    }
    const stale = 'Stale · Read interrupted'
    await hidden(scenario,stale)
    assert.equal(await send(null,'late'),0,scenario)
    await hidden(scenario+' late',stale)
    await send(null,'renew')
    await hidden(scenario+' renewed without read',stale)
    await send(observation('H2'))
    await hidden(scenario+' unverified','Stale · New snapshot unverified')
    await show('H2')
    assert.equal(await send(null,'late'),0,scenario)
    assert.equal(await page.getByRole('alert').textContent(),'Hold reason · NEEDS_REVIEW')
  }
}
