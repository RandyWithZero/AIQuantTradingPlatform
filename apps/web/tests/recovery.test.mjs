import {test} from 'node:test'
import assert from 'node:assert/strict'
import {partial} from './account-cases.mjs'
import {recoveryFixture} from './recovery-fixture.mjs'

function interrupted() {
  const f = recoveryFixture()
  const read = f.reader.begin()
  read(f.attest(structuredClone(partial)))
  assert.deepEqual(f.reader.current().snapshot,partial.body)
  f.reader.disconnect()
  f.clock.now += 10
  return f
}
const hidden = reader => assert.equal(reader.current().snapshot,undefined)

for (const [name,patch] of [
  ['duplicate watermark',{watermark:41}], ['older watermark',{watermark:40}],
  ['gap',{watermark:43}], ['wrong predecessor',{previous:40}],
  ['missing predecessor',{previous:undefined}], ['fraction',{watermark:41.5}],
  ['source',{source:'OTHER'}], ['stream',{stream:'other'}], ['scope',{scope:'SIMULATOR/B'}],
  ['incomplete',{full:false}], ['subject',{subject:'other'}], ['epoch',{epoch:0}],
  ['missing time',{asOf:undefined}], ['missing expiry',{expires:undefined}],
  ['unsafe time',{expires:Infinity}],
]) test('S07 · synthetic recovery rejects '+name, () => {
  const {reader,attest} = interrupted()
  reader.begin()(attest(structuredClone(partial),patch))
  hidden(reader)
})

for (const [name,patch] of [
  ['future',t=>({asOf:t+1})], ['before request',t=>({asOf:t-1})],
  ['expired',t=>({expires:t-1})], ['expiry equality',t=>({expires:t})],
]) test('S07 · synthetic recovery rejects time '+name, () => {
  const {reader,clock,attest} = interrupted()
  reader.begin()(attest(structuredClone(partial),patch(clock.now)))
  hidden(reader)
})

for (const [name,patch] of [
  ['subject',{subject:'other'}], ['epoch',{epoch:2}], ['scope',{scope:'SIMULATOR/B'}],
  ['role',{role:'STRATEGY'}], ['audit only',{permission:'audit:read'}], ['revoked',{allowed:false}],
  ['missing expiry',{expires:undefined}],
]) test('S07 · current permission checked at delivery and display: '+name, () => {
  for (const pending of [true,false]) {
    const {reader,session,attest} = interrupted()
    const finish = reader.begin()
    const input = attest(structuredClone(partial))
    if (!pending) {
      finish(input)
      assert.ok(reader.current().snapshot)
    }
    Object.assign(session,patch)
    if (pending) finish(input)
    hidden(reader)
    reader.begin()(partial)
    hidden(reader)
  }
})

test('S07 · response and request binding, no reuse, no watermark advance on failure', () => {
  const {reader,attest,clock} = interrupted()
  const late = reader.begin()
  const old = attest(structuredClone(partial))
  const finish = reader.begin()
  late(old)
  finish(old)
  hidden(reader)
  reader.begin()(structuredClone(attest(structuredClone(partial))))
  hidden(reader)
  const done = reader.begin()
  const changed = attest(structuredClone(partial))
  changed.body.cash.HKD = '12.35'
  done(changed)
  hidden(reader)
  reader.begin()(attest({...partial,body:{...partial.body,position:null}}))
  hidden(reader)
  const commit = reader.begin()
  const valid = attest(structuredClone(partial),{previous:41,watermark:42})
  commit(valid)
  assert.deepEqual(reader.current().snapshot,partial.body)
  clock.now += 1000
  hidden(reader)
  reader.begin()(valid)
  hidden(reader)
})

test('S07 · denial followed by reauthorization requires a new bound full response', () => {
  const {reader,session,attest,clock} = interrupted()
  session.allowed = false
  const denied = reader.begin()
  session.allowed = true
  denied(attest(structuredClone(partial)))
  hidden(reader)
  const pending = reader.begin()
  const previous = attest(structuredClone(partial))
  reader.revoke()
  pending(previous)
  hidden(reader)
  session.epoch++
  session.expires = clock.now+500
  reader.begin()(previous)
  hidden(reader)
  reader.begin()(attest(structuredClone(partial)))
  assert.deepEqual(reader.current().snapshot,partial.body)
  clock.now = session.expires
  hidden(reader)
})

test('S07 · same batch count, only a current snapshot at the next continuous watermark recovers', () => {
  const {reader,clock,attest} = interrupted()
  reader.begin()(partial)
  hidden(reader)
  reader.begin()(attest(structuredClone(partial),{previous:41,watermark:42}))
  assert.deepEqual(reader.current().snapshot,partial.body)
  reader.disconnect()
  clock.now++
  reader.begin()(attest(structuredClone(partial),{previous:41,watermark:42}))
  hidden(reader)
  reader.begin()(attest(structuredClone(partial),{previous:42,watermark:43}))
  assert.deepEqual(reader.current().snapshot,partial.body)
  reader.begin()(partial)
  hidden(reader)
})

test('S07 · extending a session cannot renew a read that already expired', () => {
  const {reader,session,attest,clock} = interrupted()
  session.expires = clock.now+1
  const finish = reader.begin()
  const response = attest(structuredClone(partial))
  clock.now++
  session.expires += 500
  finish(response)
  hidden(reader)
})

test('S07 · timestamp must advance even if the stream watermark advances', () => {
  const {reader,clock,attest} = interrupted()
  clock.now -= 10
  reader.begin()(attest(structuredClone(partial)))
  hidden(reader)
})

test('S07 · a rejected or delayed reply cannot replace verified recovery', () => {
  const {reader,attest} = interrupted()
  const late = reader.begin()
  const response = attest(structuredClone(partial))
  reader.begin()({...partial,code:403})
  reader.begin()(partial)
  hidden(reader)
  const finish = reader.begin()
  finish(attest(structuredClone(partial)))
  late(response)
  finish({...partial,code:403})
  assert.deepEqual(reader.current().snapshot,partial.body)
})
