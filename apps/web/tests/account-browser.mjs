import assert from 'node:assert/strict'
import {observation, failures} from './account-cases.mjs'
import {checkLifecycle} from './lifecycle-browser.mjs'
import {snapshot, cleared} from './screen.mjs'
import {messages} from './messages.mjs'

export async function screen(page, selector) {
  return page.evaluate(selector => {
    const root = selector ? document.querySelector(selector) : document
    const all = selector => [...root.querySelectorAll(selector)]
    return {
      books:all('.book,[aria-label="Account values"],[aria-label="账户数据"]').map(el => el.getAttribute('aria-label')),
      status:root.querySelector('[role=status]').textContent,
      fields:all('.cash > div,.position > div').map(row =>
        [row.querySelector('dt').textContent,row.querySelector('dd').textContent]),
      alerts:all('[role=alert]').map(el => el.textContent),
      text:(selector ? root : document.body).textContent,
    }
  },selector)
}

export async function checkAccountCases({page, open, send, checkMarkets, shot, locale, t, switchBack, layout, requests}) {
  async function hidden(id, label, lang = locale) {
    cleared(id,lang,label,await screen(page))
  }

  async function show(id) {
    await send(observation(id),'attested')
    await checkSnapshot(id)
  }

  async function checkSnapshot(id, lang = locale) {
    const book = page.getByRole('region',{name:messages(lang)('Account values'),exact:true})
    assert.ok(await book.isVisible(),id)
    const view = await screen(page)
    snapshot(id,lang,view)
    assert.match(await book.innerText(),lang === 'zh-CN' ? /汇率时点未知 · 无合并估值/ : /FX time unknown · No combined valuation/)
    assert.equal(await book.getByRole('alert').count(),id === 'H2' ? 1 : 0)
    if (id === 'H2') assert.ok(await book.getByRole('alert').isVisible())
    await checkMarkets(page,id,{},lang)
    console.log(JSON.stringify({id,lang,code:200,actual:view.fields,context:'synthetic proof'}))
  }

  // Inspect synchronous DOM at the actual focus and scroll calls. A blank
  // result after navigation alone cannot establish the ordering.
  for (const mode of ['valid','gap','revoke']) {
    await open('synthetic')
    await show('H2')
    if (mode !== 'valid') await send(null,mode)
    if (mode === 'revoke') await hidden(mode,'Read denied')
    else if (mode === 'gap') await hidden(mode,'Stale · Read interrupted')
    else await checkSnapshot('H2')
    const before = requests()
    const events = await page.evaluate(() => {
      const target = document.getElementById('account')
      const events = []
      function observe(method) {
        const original = target[method]
        target[method] = function (...args) {
          events.push([method,!!document.querySelector('.book'),!!document.querySelector('[role=alert]'),
            /NEEDS_REVIEW|960\.00|12\.34|900\.00|60\.00/.test(document.body.textContent)])
          return original.apply(this,args)
        }
      }
      observe('focus')
      observe('scrollIntoView')
      try {
        document.querySelector('nav [aria-controls=account]').click()
        return events
      } finally {
        delete target.focus
        delete target.scrollIntoView
      }
    })
    const visible = mode === 'valid'
    assert.deepEqual(events,['focus','scrollIntoView'].map(method => [method,visible,visible,visible]),mode)
    if (visible) await checkSnapshot('H2')
    else await hidden(mode,mode === 'gap' ? 'Stale · Read interrupted' : 'Read denied')
    assert.equal(requests(),before,mode+' navigation generated a request')
    console.log(JSON.stringify({locale,mode,events,requestsAdded:0,physicalFrames:'UNKNOWN'}))
  }

  await open('synthetic')
  await send(observation('P1'))
  await hidden('unbound P1','Stale · New snapshot unverified')
  for (const id of ['Z1','Z2','Z3','P1','H2']) {
    await show(id)
    await switchBack(lang => checkSnapshot(id,lang))
    await checkSnapshot(id)
    await shot(id)
  }
  await layout('account-review',() => checkSnapshot('H2'))
  await shot('account-review')
  await open('auditor')
  await show('P2')
  await switchBack(lang => checkSnapshot('P2',lang))
  await layout('auditor',() => checkSnapshot('P2'))

  const completed = new Set()
  for (const id of failures) {
    const error = observation(id)
    const label = id === 'H1' ? 'HOLD · Read failed' : 'Read denied'
    assert.equal(error.code, id === 'H1' ? 503 : 403)
    assert.equal(error.cache, null)
    assert.deepEqual(error.body, {detail:id === 'H1' ? 'HOLD' : 'FORBIDDEN'})
    for (const variant of ['original','pr26']) {
      const key = id+'-'+variant
      const input = variant === 'original' ? error : {...error, cache:'no-store'}
      console.log(JSON.stringify({key, code:input.code, cache:input.cache, expected:label}))
      await open('synthetic')
      await show('H2')
      // Keep a request-bound P1 completion for the late-callback check.
      assert.equal(await send(observation('P1'),'defer'), 1, key)
      await hidden(key+' pending','Awaiting snapshot')
      if (id === 'H1') await shot('pending')
      // Also verify the direct transition out of a populated, warned page.
      await show('H2')
      await send(input)
      await hidden(key,label)
      await switchBack(lang => hidden(key,label,lang))
      await hidden(key+' switched',label)
      await checkMarkets(page, key)
      for (let n=0; n<2; n++) {
        assert.equal(await send(null,'late'), 0, key+' old callback repainted')
        await hidden(key+' late '+n,label)
      }
      if (id === 'H1' || id === 'H3') await shot('account-cleared-'+key)
      await send(observation('P1'))
      await hidden(key+' replay','Stale · New snapshot unverified')
      await page.reload()
      await hidden(key+' reload','No snapshot')
      completed.add(key)
      console.log(JSON.stringify({key, cleared:true, lateCommits:0, replayHidden:true}))
    }
  }
  assert.equal(completed.size,18)
  // Keep the original GET cases separate from these extended P1 inputs.
  const p1 = observation('P1')
  const hold503 = {...p1,code:503,body:{detail:'HOLD'}}
  for (const [hold,error,label] of [
    [null,null,'Invalid snapshot'],
    ['ALIAS_CONFLICT',{...hold503,read:undefined},'Read denied'],
    ['EXECUTION_CONFLICT',{...hold503,source:'OTHER'},'Invalid source or scope'],
    ['LIMIT_EXCEEDED',{...hold503,body:null},'Read failed'],
    ['CORRECTION_CONFLICT',{...hold503,body:{detail:'OTHER'}},'Read failed'],
    ['UNKNOWN_EXECUTION',{...p1,cache:null},'Invalid snapshot'],
    ['RECONCILE_REQUIRED',{...hold503,path:p1.path+'/audit'},'Invalid source or scope'],
  ]) {
    await open('synthetic')
    const baseline = requests(), key = hold ?? 'no hold'
    assert.equal(await send(p1,'defer'),1,key)
    const input = observation('P1')
    input.body.hold = hold
    input.body.cash.EUR = '87.60'
    assert.equal(await send(input,'attested'),2,key)
    await switchBack(async lang => {
      const copy = messages(lang), view = await screen(page)
      const reason = copy('Hold reason · {reason}').replace('{reason}',hold ?? copy('None reported'))
      assert.equal(view.status,copy('Verified synthetic snapshot'))
      assert.ok(await page.locator('.book .cash').isVisible(),key)
      assert.deepEqual(view.fields.filter(([name])=>name.startsWith('EUR')),
        [[copy('{currency} cash').replace('{currency}','EUR'),'87.60']])
      assert.deepEqual(view.alerts,hold ? [reason] : [])
      assert.equal(view.text.split(reason).length,2,key)
      assert.equal(await page.locator('.book .hold,.book [role=alert]').innerText(),reason)
      assert.equal(await page.locator('.book .note').innerText(),
        copy('FX time unknown · No combined valuation · SYNTH has no market assignment'))
      assert.deepEqual(await send(null,'inspect-read'),{
        binding:{ticket:2,request:2,epoch:1,k:41},starts:2,checks:1,k:41,
      })
    })
    async function empty(lang,expected) {
      const view = await screen(page)
      cleared(key,lang,expected,view)
      assert.doesNotMatch(view.text,/EUR|None reported|未报告/)
      if (hold) assert.ok(!view.text.includes(hold))
      assert.deepEqual(await send(null,'inspect-read'),{binding:null,starts:3,checks:1,k:41})
      assert.equal(requests(),baseline,key)
    }
    assert.equal(await send(null,'begin-error'),1,key)
    await empty(locale,'Awaiting snapshot')
    assert.equal(await send(error,'finish-error'),1,key)
    const phases = []
    await switchBack(async lang => {
      await empty(lang,label)
      phases.push(lang)
      if (phases.length===1) return
      const result = await send(null,'deliver-pending')
      assert.deepEqual(result,{calls:1,total:phases.length-1,commits:0,values:false,alert:false},key)
      await empty(lang,label)
      console.log(JSON.stringify({key,locale,lang,label,...result,physicalFrames:'UNKNOWN'}))
    })
    assert.deepEqual(phases,[locale,locale==='en'?'zh-CN':'en',locale])
  }
  await checkLifecycle({page, open, send, hidden, show, checkSnapshot, t, switchBack, shot})
}
