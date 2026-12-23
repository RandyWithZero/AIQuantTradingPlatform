import assert from 'node:assert/strict'
import {observation, failures} from './account-cases.mjs'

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

export async function checkAccountCases({page, open, send, checkMarkets, shot}) {
  const book = page.getByRole('region',{name:'Account values'})
  const status = page.getByRole('status')
  async function hidden(id, label) {
    assert.equal(await book.count(), 0, id)
    assert.equal(await page.getByRole('alert').count(), 0, id)
    assert.equal(await status.textContent(), label, id)
    // Also catch stale text moved outside the region or merely hidden with CSS.
    assert.doesNotMatch(await page.locator('body').textContent(),
      /SYNTH\b|\d+\.\d{2}\b|\d+ shares|NEEDS_REVIEW|Partially filled|Hold reason|Booking batches|FORBIDDEN/, id)
  }

  async function show(id) {
    await send(observation(id),'attested')
    assert.equal(await status.textContent(), 'Verified synthetic snapshot')
    assert.ok(await book.isVisible(), id)
    const actual = await book.locator('dl > div').evaluateAll(rows =>
      Object.fromEntries(rows.map(row => [row.querySelector('dt').textContent, row.querySelector('dd').textContent])))
    const [usd,hkd,available,reserved,qty,batches,phase] = expected[id]
    assert.deepEqual(actual, {
      'USD cash':usd, 'HKD cash':hkd, 'USD available':available, 'USD reserved':reserved,
      Instrument:'SYNTH', Quantity:qty, 'Booking batches':batches, 'Ledger status':phase,
    }, id)
    assert.match(await book.innerText(), /FX time unknown · No combined valuation/)
    assert.equal(await book.getByRole('alert').count(), id === 'H2' ? 1 : 0)
    if (id === 'H2') assert.equal(await book.getByRole('alert').textContent(), 'Hold reason · NEEDS_REVIEW')
    await checkMarkets(page, id)
    console.log(JSON.stringify({id, code:200, actual, context:'synthetic proof'}))
  }

  await open('synthetic')
  await send(observation('P1'))
  await hidden('unbound P1','Stale · New snapshot unverified')
  for (const id of ['Z1','Z2','Z3','P1','H2']) await show(id)
  await shot('account-review')
  await open('auditor')
  await show('P2')

  for (const id of failures) {
    await open('synthetic')
    await show('H2')
    const error = observation(id)
    const label = id === 'H1' ? 'HOLD · Read failed' : 'Read denied'
    await send(error)
    await hidden(id,label)
    await checkMarkets(page, id)
    if (id === 'H1' || id === 'H3') await shot('account-cleared-'+id)
    await send(observation('P1'))
    await hidden(id+' replay','Stale · New snapshot unverified')
    console.log(JSON.stringify({id, code:error.code, cache:error.cache, label, cleared:true}))
  }
}
