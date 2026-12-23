import {test} from 'node:test'
import assert from 'node:assert/strict'
import {partial} from './account-cases.mjs'
import {createReader, quoteAge, expiry, ledgerLabels} from '../src/status.ts'

const observation = (body) => ({...partial, body:{...partial.body, ...body}})
const accepted = observation({
  status:'ACCEPTED', batch_count:0, cash:{USD:'1000.00', HKD:'12.34'},
  position:{...partial.body.position, qty:'0'}, reserved_usd:'100.00',
})
const filled = observation({
  status:'FILLED', batch_count:2, cash:{USD:'900.00', HKD:'12.34'},
  position:{...partial.body.position, qty:'10'}, reserved_usd:'0.00',
})
const view = input => {
  const reader = createReader()
  reader.begin()(input)
  return reader.current()
}
test('S01 · zero shares, batch count, reserved and real zero cash survive', () => {
  for (const input of [accepted, observation({...filled.body, batch_count:1}),
    observation({...filled.body,cash:{USD:'0.00'},available_usd:'0.00'})]) {
    assert.deepEqual(view(input).snapshot, input.body)
  }
})
test('S01 · amounts beyond safe integer cents remain exact', () => {
  const cash = {USD:'999999999999999999.99'}
  assert.ok(view(observation({cash,available_usd:'999999999999999939.99'})).snapshot)
  assert.equal(view(observation({cash,available_usd:'999999999999999939.98'})).snapshot, undefined)
})
test('S07 · interrupted read, replay and denial never restore a stale value', () => {
  const reader = createReader()
  reader.begin()(accepted)
  const stale = reader.begin()
  reader.disconnect()
  stale(partial)
  assert.match(reader.current().label, /Stale/)
  assert.equal(reader.current().snapshot, undefined)
  const old = reader.begin()
  reader.begin()({...partial,code:403})
  old(partial)
  assert.equal(reader.current().label,'Read denied')
  reader.begin()(filled)
  assert.equal(reader.current().snapshot,undefined)
  assert.match(reader.current().label,/Stale/)
})
test('S12 · old read cannot replace newer complete ledger', () => {
  const reader = createReader()
  const six = observation({cash:{USD:'940.00'},position:{...partial.body.position,qty:'6'},reserved_usd:'40.00'})
  reader.begin()(six)
  assert.deepEqual(reader.current().snapshot, six.body)
  const old = reader.begin()
  reader.begin()(filled)
  old(six)
  assert.deepEqual(reader.current().snapshot,filled.body)
})
test('S14 · 200 with hold, 503 HOLD and empty result are distinct', () => {
  assert.equal(view(observation({...accepted.body, hold:'RECONCILE_REQUIRED'})).snapshot.reserved_usd,'100.00')
  assert.equal(view({...partial,code:503,body:{detail:'HOLD'}}).label,'HOLD · Read failed')
  assert.equal(view({...partial,body:null}).snapshot, undefined)
})
const t = Date.parse('2026-01-05T14:30:00.000Z')
for (const [age,expected] of [[-1,'Future timestamp'],[0,'Within window'],[4999,'Within window'],[5000,'Expired'],[5001,'Expired']]) {
  test('S15 · quote age '+age, () => assert.equal(quoteAge(t,t-age),expected))
}
test('S15/16 · missing and invalid times', () => {
  assert.equal(quoteAge(t),'Missing')
  assert.equal(quoteAge(t,NaN),'Unknown')
  assert.equal(expiry(t),'Unknown')
})
for (const delta of [-1,0,1]) {
  test('S16 · expiry offset '+delta, () =>
    assert.equal(expiry(t+60000+delta,t+60000),delta < 0 ? 'Before expiry':'Expired'))
}
test('S24 · request and submission are not ledger acceptance, cancellation is pending', () => {
  for (const status of ['REQUESTED','SUBMITTED','CANCELLED']) assert.equal(view(observation({status})).snapshot,undefined)
  for (const status of ['ACCEPTED','ACK','PARTIAL','CANCEL_PENDING','FILLED']) {
    const base = status==='FILLED' ? filled : ['ACCEPTED','ACK'].includes(status) ? accepted : partial
    const body = view(observation({...base.body,status})).snapshot
    assert.equal(body.reserved_usd,base.body.reserved_usd)
    assert.equal(body.status,status)
  }
  assert.equal(new Set(Object.values(ledgerLabels)).size,5)
})
for (const key of Object.keys(partial.body)) {
  test('S26 · missing '+key, () => {
    const input = structuredClone(partial)
    delete input.body[key]
    assert.equal(view(input).snapshot,undefined)
  })
}
test('S26 · malformed inputs fail closed', () => {
  for (const change of [
    {schema_version:'2.0.0'}, {environment:'LIVE'}, {account_id:'B'}, {cash:{HKD:'960.00'}},
    {cash:{USD:'960.00', bad:'12.34'}}, {reserved_usd:'60.000'}, {reserved_usd:60},
    {position:{...partial.body.position,qty_unit:'CONTRACT'}}, {position:{...partial.body.position,qty:'0.1'}},
    {position:{...partial.body.position,instrument_id:'US-S'}}, {hold:'<img>'}, {total_value:'0.00'},
    {batch_count:null}, {batch_count:-1}, {fx_as_of:0}, {status:'constructor'}, {note:'allow'},
  ]) assert.equal(view(observation(change)).snapshot,undefined)
})
test('S26 · scoped read only, no audit or alternate path', () => {
  for (const change of [
    {read:undefined},{read:{...partial.read,role:'STRATEGY'}},{read:{...partial.read,result:'FORBIDDEN'}},
    {read:{...partial.read,scope:'SIMULATOR/B'}},{read:{...partial.read,permission:'audit:read'}},
    {path:partial.path+'/audit'}, {source:'OTHER'}, {cache:''}, {code:403}, {code:500},
  ]) assert.equal(view({...partial,...change}).snapshot,undefined)
  assert.ok(view({...partial,read:{...partial.read,role:'AUDITOR'}}).snapshot)
})
test('S26 · inconsistent booking, status and reserve are rejected', () => {
  for (const patch of [
    {batch_count:0}, {batch_count:5}, {status:'FILLED'}, {status:'ACK'},
    {position:{...partial.body.position,qty:'1000000000'}},
    {reserved_usd:'0.00',available_usd:'960.00'},
  ]) assert.equal(view(observation(patch)).snapshot,undefined)
})

for (const [reason, invalidate] of [
  ['disconnect', r => r.disconnect()],
  ['403', r => r.begin()({...partial, code:403})],
  ['revocation', r => r.revoke()],
  ['revoked response', r => r.begin()({...partial,read:{...partial.read,result:'REVOKED'}})],
  ['no read proof', r => r.begin()({...partial,read:undefined})],
  ['wrong scope', r => r.begin()({...partial,read:{...partial.read,scope:'SIMULATOR/B'}})],
  ['503', r => r.begin()({...partial,code:503,body:{detail:'HOLD'}})],
  ['incomplete', r => r.begin()(observation({cash:null}))],
]) {
  test('S07 · '+reason+' persists across new requests and repeated callbacks', () => {
    const reader = createReader()
    reader.begin()(partial)
    assert.deepEqual(reader.current().snapshot,partial.body)
    const late = reader.begin()
    invalidate(reader)
    const blocked = reader.current()
    assert.equal(blocked.snapshot,undefined)
    late(filled)
    assert.deepEqual(reader.current(),blocked)
    for (const input of [partial,structuredClone(partial),accepted,filled,
      {...partial,complete:true,watermark:42,asOf:1234,authorized:true}]) {
      const finish = reader.begin()
      assert.equal(reader.current().snapshot,undefined)
      late(partial)
      finish(input)
      finish(filled)
      assert.match(reader.current().label,/Stale/)
      assert.equal(reader.current().snapshot,undefined)
    }
  })
}
