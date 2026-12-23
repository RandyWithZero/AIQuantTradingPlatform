import assert from 'node:assert/strict'
import {observation, failures} from './account-cases.mjs'
import {checkLifecycle} from './lifecycle-browser.mjs'

// Independent screen expectations from the fixed synthetic ledger examples.
// Cash, available, reserved, quantity and batch count are different fields.
const zero = ['100.00','0.00','0.00','100.00','0 shares','0','Accepted']
const partial = ['960.00','12.34','900.00','60.00','4 shares','1','Partially filled']
const expected = {
  Z1:zero,
  Z2:['0.00','0.00','0.00','0.00','10 shares','2','Filled'],
  Z3:['100.00','Not provided',...zero.slice(2)],
  P1:partial, P2:partial, H2:partial,
}

export async function checkAccountCases({page, open, send, checkMarkets, shot, locale, t, switchBack, layout}) {
  const book = page.getByRole('region',{name:t('Account values')})
  const status = page.getByRole('status')
  async function hidden(id, label) {
    assert.equal(await page.locator('.book, [aria-label="Account values"], [aria-label="账户数据"], [role="alert"]').count(), 0, id)
    assert.equal(await status.textContent(), t(label), id)
    // Also catch stale text moved outside the region or merely hidden with CSS.
    assert.doesNotMatch(await page.locator('body').textContent(),
      /SYNTH\b|\d+\.\d{2}\b|\d+ shares|NEEDS_REVIEW|Partially filled|Hold reason|Booking batches|FORBIDDEN|部分成交|暂挂原因|入账批次|\d+ 股/, id)
    if (label === 'Read denied') assert.doesNotMatch(await page.locator('body').textContent(), /HOLD/, id)
  }

  async function show(id) {
    await send(observation(id),'attested')
    await checkSnapshot(id)
  }

  async function checkSnapshot(id) {
    assert.equal(await status.textContent(), t('Verified synthetic snapshot'))
    assert.ok(await book.isVisible(), id)
    const actual = await book.locator('dl > div').evaluateAll(rows =>
      Object.fromEntries(rows.map(row => [row.querySelector('dt').textContent, row.querySelector('dd').textContent])))
    const [usd,hkd,available,reserved,qty,batches,phase] = expected[id]
    assert.deepEqual(actual, locale === 'en' ? {
      'USD cash':usd, 'HKD cash':hkd, 'USD available':available, 'USD reserved':reserved,
      Instrument:'SYNTH', Quantity:qty, 'Booking batches':batches, 'Ledger status':phase,
    } : {
      'USD 现金余额':usd, 'HKD 现金余额':id === 'Z3' ? '未提供' : hkd,
      'USD 可用资金':available, 'USD 预留资金':reserved,
      产品标识:'SYNTH', 数量:qty.replace(' shares',' 股'), 入账批次:batches, 账本状态:t(phase),
    }, id)
    assert.match(await book.innerText(), locale === 'zh-CN' ? /汇率时点未知 · 无合并估值/ : /FX time unknown · No combined valuation/)
    assert.equal(await book.getByRole('alert').count(), id === 'H2' ? 1 : 0)
    if (id === 'H2') assert.equal(await book.getByRole('alert').textContent(), locale === 'en' ? 'Hold reason · NEEDS_REVIEW' : '暂挂原因 · NEEDS_REVIEW')
    await checkMarkets(page, id)
    console.log(JSON.stringify({id, code:200, actual, context:'synthetic proof'}))
  }

  await open('synthetic')
  await send(observation('P1'))
  await hidden('unbound P1','Stale · New snapshot unverified')
  for (const id of ['Z1','Z2','Z3','P1','H2']) {
    await show(id)
    await switchBack()
    await checkSnapshot(id)
    await shot(id)
  }
  await layout('account-review',() => checkSnapshot('H2'))
  await shot('account-review')
  await open('auditor')
  await show('P2')
  await switchBack()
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
      await switchBack()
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
  await checkLifecycle({page, open, send, hidden, show, checkSnapshot, t, switchBack, shot})
}
