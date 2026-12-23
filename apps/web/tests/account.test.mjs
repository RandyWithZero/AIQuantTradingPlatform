import assert from 'node:assert/strict'
import {test} from 'node:test'
import {accountPage} from '../src/page.ts'
import {observation, successes, failures} from './account-cases.mjs'
import {recoveryFixture} from './recovery-fixture.mjs'
import cases from './get-ae9475c.json' with {type:'json'}

function screen(role = 'VIEWER') {
  const f = recoveryFixture()
  f.session.role = role
  const frames = []
  const page = accountPage(state => frames.push(state), f.startCheck)
  return {
    begin: page.begin,
    current: () => frames.at(-1),
    show(id) {
      f.clock.now++
      const deliver = page.begin()
      deliver(f.attest(observation(id)))
    },
  }
}

test('fixed account GET cases cover six snapshots and nine errors', () => {
  assert.deepEqual(Object.keys(cases).sort(), [...successes,...failures].sort())
  for (const item of Object.values(cases)) assert.equal(item.request.method, 'GET')
})

for (const id of successes) {
  test(id+' · a bare v1 response has no fresh read proof', () => {
    const s = screen(id === 'P2' ? 'AUDITOR' : 'VIEWER')
    assert.equal(s.current().snapshot, undefined)
    s.begin()(observation(id))
    assert.equal(s.current().snapshot, undefined)
    s.show(id)
    const body = s.current().snapshot
    assert.deepEqual(body, cases[id].response.body)
    assert.equal(body.total_value, null)
    assert.equal(body.fx_as_of, null)
  })
}

test('Z1–Z3 · preserve zero balances, absent currency and empty valuation separately', () => {
  const s = screen()
  s.show('Z1')
  const first = s.current().snapshot
  assert.deepEqual(first.cash, {USD:'100.00', HKD:'0.00'})
  assert.deepEqual([first.reserved_usd,first.available_usd,first.position.qty,first.batch_count],
    ['100.00','0.00','0',0])
  s.show('Z2')
  const filled = s.current().snapshot
  assert.deepEqual([filled.cash.USD,filled.reserved_usd,filled.available_usd,filled.position.qty,filled.batch_count],
    ['0.00','0.00','0.00','10',2])
  s.show('Z3')
  assert.deepEqual(s.current().snapshot.cash, {USD:'100.00'})
})

test('H2 · correction warning preserves the partial fill, cash and reservation', () => {
  const s = screen()
  s.show('P1')
  const before = s.current().snapshot
  assert.equal(before.hold, null)
  s.show('H2')
  assert.deepEqual(s.current().snapshot, {...before, hold:'NEEDS_REVIEW'})
})

for (const id of failures) {
  const hold = id === 'H1'
  const label = hold ? 'HOLD · Read failed' : 'Read denied'
  test(id+' · clear on error even with no cache header, reject stale completions', () => {
    const error = observation(id)
    assert.equal(error.code, hold ? 503 : 403)
    assert.deepEqual(error.body, {detail:hold ? 'HOLD' : 'FORBIDDEN'})
    assert.equal(error.cache, null)
    // The no-store variation is a synthetic control, separate from the capture.
    for (const cache of [null,'no-store']) {
      const s = screen()
      s.show('H2')
      assert.equal(s.current().snapshot.hold, 'NEEDS_REVIEW')
      const late = s.begin()
      assert.equal(s.current().snapshot, undefined)
      const finish = s.begin()
      finish({...error, cache})
      assert.deepEqual(s.current(), {label})
      late(observation('P1'))
      finish(observation('Z1'))
      assert.deepEqual(s.current(), {label})
      for (const key of ['H2','P1','Z2']) {
        s.begin()(observation(key))
        assert.equal(s.current().snapshot, undefined)
      }
    }
  })
}
