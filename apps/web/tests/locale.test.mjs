import assert from 'node:assert/strict'
import {test} from 'node:test'
import {decimal, utcTime, languagePreference, preferenceKey, translate, zh} from '../src/locale.ts'
import {accountPage} from '../src/page.ts'
import {recoveryFixture} from './recovery-fixture.mjs'
import {observation, failures, successes} from './account-cases.mjs'
import {rows, messages} from './messages.mjs'

test('every key matches the bilingual page inventory with identical parameters', () => {
  assert.deepEqual(rows.map(row => row[4]).sort(), Object.keys(zh).sort())
  const slots = text => (text.match(/\{\w+\}/g) ?? []).sort()
  for (const row of rows) {
    assert.equal(row.length, 6)
    assert.ok(row.every(field => field.trim().length > 0))
    const [, , , , key, value] = row
    assert.equal(translate('zh-CN', key), value)
    assert.equal(translate('en', key), key)
    assert.deepEqual(slots(key), slots(value))
    assert.doesNotMatch(key, /\p{Script=Han}/u)
    assert.match(value, /\p{Script=Han}/u)
    assert.doesNotMatch(value.replace(/\{\w+\}|QuantLab|LOCAL_SIM|SYNTH|HOLD|USD|v1\.0\.0/g,''), /[a-zA-Z]/)
  }
})

test('only a valid language persists, even across fresh instances', () => {
  const store = new Map()
  const open = () => languagePreference(() => ({
    getItem:key => store.get(key), setItem:(key,value) => store.set(key,value),
  }))
  for (const bad of [undefined, null, '', 'EN', '{}', 'en-US']) {
    store.set(preferenceKey,bad)
    assert.equal(open().locale,'zh-CN')
  }
  for (const locale of ['en','zh-CN']) {
    const preference = open()
    preference.select(locale)
    preference.select('invalid')
    assert.equal(preference.locale,locale)
    assert.equal(open().locale,locale)
    assert.deepEqual([...store],[[preferenceKey,locale]])
    assert.equal(preference.unavailable,false)
  }
})

test('disabled storage, read-only storage and silently discarded writes', () => {
  const denied = () => { throw Error('disabled') }
  for (const storage of [denied, () => undefined, () => ({getItem:() => null,setItem:denied}),
    () => ({getItem:() => null, setItem:() => {}})]) {
    const pref = languagePreference(storage)
    assert.equal(pref.locale,'zh-CN')
    pref.select('en')
    assert.equal(pref.locale,'en')
    assert.equal(pref.unavailable,true)
    assert.equal(languagePreference(storage).locale,'zh-CN')
    pref.select('zh-CN')
    assert.equal(pref.locale,'zh-CN')
  }
})

test('exact ledger strings and UTC milliseconds survive a round trip', () => {
  const instant = Date.parse('2026-01-05T00:00:00.007Z')
  for (const locale of ['zh-CN','en','zh-CN']) {
    for (const n of ['0','0.00','+0.01','-0.00','-12.34','100','999999999999999999.99'])
      assert.equal(decimal(locale,n),n)
    const time = utcTime(locale,instant)
    assert.match(time,locale === 'en' ? /January 5, 2026/ : /2026年1月5日/)
    assert.match(time,/00:00:00\.007 UTC$/)
    assert.equal(utcTime(locale,NaN),messages(locale)('Unknown'))
  }
})

function fixture(role = 'VIEWER') {
  const f = recoveryFixture()
  f.session.role = role
  let state, schedules = 0
  f.authority.schedule = () => { schedules++; return () => {} }
  const page = accountPage(next => { state = next }, f.authority)
  return {
    f, page, schedules:() => schedules, state:() => state,
    show(id) {
      f.clock.now++
      const finish = page.begin()
      finish(f.attest(observation(id)))
    },
  }
}

for (const id of successes) test(id+' · language repaint retains exact fields and deadline', () => {
  const s = fixture(id === 'P2' ? 'AUDITOR' : 'VIEWER')
  s.show(id)
  for (const locale of ['zh-CN','en','zh-CN']) {
    s.page.repaint()
    const {snapshot,label} = s.state()
    assert.deepEqual(snapshot, observation(id).body)
    assert.equal(translate(locale,label),messages(locale)('Verified synthetic snapshot'))
    assert.equal(s.schedules(),1)
  }
})

for (const id of failures) test(id+' · both error headers stay cleared on repaint and late delivery', () => {
  for (const cache of [null,'no-store']) {
    const s = fixture()
    s.show('H2')
    const late = s.page.begin()
    const receipt = s.f.attest(observation('P1'))
    s.show('H2')
    assert.equal(s.state().snapshot.hold,'NEEDS_REVIEW')
    s.page.begin()({...observation(id), cache})
    for (const locale of ['zh-CN','en','zh-CN']) {
      s.page.repaint()
      late(receipt)
      assert.equal(s.state().snapshot,undefined)
      assert.equal(translate(locale,s.state().label),messages(locale)(id === 'H1' ? 'HOLD · Read failed' : 'Read denied'))
    }
  }
})

for (const cause of ['gap','deadline','revoke']) test('repaint rechecks '+cause+' before rendering', () => {
  const s = fixture()
  s.show('H2')
  assert.ok(s.state().snapshot)
  if (cause === 'gap') s.f.session.allowed = false
  if (cause === 'deadline') s.f.clock.now += 999
  if (cause === 'revoke') s.page.clear('revoke')
  s.page.repaint()
  assert.equal(s.state().snapshot,undefined)
  s.f.session.allowed = true
  s.page.repaint()
  assert.equal(s.state().snapshot,undefined)
  assert.equal(s.schedules(),1)
})

for (const [locale,expected] of [
  ['en','January 5, 2026 at 14:30:00.000 UTC'],
  ['zh-CN','2026年1月5日 14:30:00.000 UTC'],
]) test('S15 full UTC copy in '+locale, () => {
  const actual = utcTime(locale,Date.parse('2026-01-05T14:30:00Z'))
  console.log('S15',locale,actual)
  assert.equal(actual,expected)
})
