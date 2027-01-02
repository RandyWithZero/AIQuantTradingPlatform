import assert from 'node:assert/strict'
import {observation} from './account-cases.mjs'

// Sample the DOM on adjacent animation callbacks. Neither a callback timestamp
// nor a screenshot timestamps the actual composited frame seen by the user.
async function transition(page, scenario) {
  const trace = await page.evaluate(async scenario => {
    const sample = () => ({
      utc:Date.now(), monotonic:performance.now(),
      values:!!document.querySelector('.book'),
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

// Each first delivery needs its own P1. Restoration and a prior delivery can
// both invalidate a pending read independently of suspension.
async function checkPendingReads({page, open, send, hidden, checkSnapshot, t, switchBack}) {
  const stale = 'Stale · Read interrupted'
  async function begin(key) {
    await open('synthetic')
    assert.equal(await send(observation('P1'),'defer'),1,key+' begin')
    await hidden(key+' pending','Awaiting snapshot')
    await switchBack(lang => hidden(key,'Awaiting snapshot',lang))
    await hidden(key+' switched','Awaiting snapshot')
    assert.equal(await page.evaluate(() => document.visibilityState),'visible',key+' foreground')
  }

  async function deliver(key, total, visible) {
    const step = key+' callback '+total
    const observed = await send(null,'deliver-pending')
    console.log(JSON.stringify({key,...observed,physicalFrames:'UNKNOWN'}))
    assert.deepEqual(observed,{
      calls:1, total, commits:visible ? 1 : 0, values:visible, alert:false,
    },step)
    if (visible) {
      await checkSnapshot('P1')
      assert.equal(await page.locator('[role="alert"]').count(),0,step)
    } else {
      await hidden(step,stale)
    }
  }

  const control = 'P1-pending-foreground'
  await begin(control)
  await deliver(control,1,true)

  for (const scenario of ['background','history']) {
    for (const phase of ['suspended','restored']) {
      const key = 'P1-pending-'+scenario+(phase === 'suspended' ? '-suspended' : '')
      await begin(key)
      await page.evaluate(({scenario,expected}) => {
        if (document.querySelector('[role="status"]').textContent !== expected)
          throw new Error('P1 no longer pending')
        if (scenario === 'background') {
          Object.defineProperty(document,'visibilityState',{configurable:true, value:'hidden'})
          document.dispatchEvent(new Event('visibilitychange'))
        } else {
          window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true}))
        }
      },{scenario,expected:t('Awaiting snapshot')})
      try {
        await hidden(key+' suspended',stale)
        if (phase === 'suspended') await deliver(key,1,false)
      } finally {
        await page.evaluate(scenario => {
          if (scenario === 'background') {
            delete document.visibilityState
            document.dispatchEvent(new Event('visibilitychange'))
          } else {
            window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true}))
          }
        },scenario)
      }
      assert.equal(await page.evaluate(() => document.visibilityState),'visible',key+' restored')
      await hidden(key+' restored',stale)
      if (phase === 'restored') {
        await deliver(key,1,false)
        await deliver(key,2,false)
      }
    }
  }
}

export async function checkLifecycle({page, open, send, hidden, show, checkSnapshot, t, switchBack, shot}) {
  await checkPendingReads({page,open,send,hidden,checkSnapshot,t,switchBack})

  await open('synthetic')
  await send(null,'no-bound')
  await send(observation('H2'),'attested')
  await hidden('missing clear bound','Stale · New snapshot unverified')

  await shot('unverified')
  await open('synthetic')
  await show('H2')
  await send(null,'gap')
  await hidden('gap before switch','Stale · Read interrupted')
  await switchBack(lang => hidden('gap during switch','Stale · Read interrupted',lang))
  await hidden('switch after gap','Stale · Read interrupted')
  await shot('gap')

  for (const scenario of ['background','history','short-snapshot','short-auth','late-notice']) {
    await open('synthetic')
    await send(observation('P1'),'defer')
    let deadline
    if (scenario.startsWith('short-')) deadline = await send(observation('H2'),scenario)
    else await show('H2')
    const trace = await transition(page,scenario)
    console.log(JSON.stringify({scenario, deadline, ...trace, physicalFrames:'UNKNOWN',
      lateNoticeRisk:trace.gap?.values ? 'Old DOM retained. FAIL if visible at gap' : undefined}))
    for (const frame of [trace.gap,trace.firstEmpty,trace.restored,trace.firstAfterRestore].filter(Boolean)) {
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
    await switchBack(lang => hidden(scenario,stale,lang))
    await hidden(scenario+' switched',stale)
    assert.equal(await send(null,'late'),0,scenario)
    await hidden(scenario+' late',stale)
    await send(null,'renew')
    await hidden(scenario+' renewed without read',stale)
    await send(observation('H2'))
    await hidden(scenario+' unverified','Stale · New snapshot unverified')
    await show('H2')
    assert.equal(await send(null,'late'),0,scenario)
    assert.equal(await page.getByRole('alert').textContent(),t('Hold reason · {reason}').replace('{reason}','NEEDS_REVIEW'))
  }
}
