import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {readContracts} from './history.mjs'
import {events, optionText} from './locale.mjs'
import zh from './messages.json' with {type:'json'}
import {copy, expected} from './expectations.mjs'

const html = readFileSync(new URL('../dist/option_replay/index.html', import.meta.url),'utf8')
const raw = html.split('<script id="replay" type="application/json">')[1].split('</script>')[0]

test('six-column inventory covers shared and report copy, including all event labels', () => {
  const keys = copy.map(row => row[4])
  assert.equal(new Set(keys).size, keys.length)
  assert.deepEqual(copy.filter(r => r[0]==='option').map(r => r[4]).sort(),Object.keys(zh).sort())
  const slots = s => (s.match(/\{\w+\}/g) ?? []).sort()
  for (const row of copy) {
    assert.equal(row.length,6)
    assert.ok(row.every(s => s.trim()))
    const [,,,,key,value] = row
    assert.equal(optionText('zh-CN',key), value)
    assert.equal(optionText('en',key), key)
    assert.deepEqual(slots(value),slots(key))
    assert.doesNotMatch(key,/\p{Script=Han}/u)
    assert.match(value,/\p{Script=Han}/u)
    assert.doesNotMatch(value.replace(/LOCAL_SIM|\{id\}/g,''),/[A-Za-z{}]/)
  }
  assert.throws(() => optionText('en','Absent'), RangeError)
  for (const row of expected.flatMap(c => c.events)) assert.ok(keys.includes(events[row.kind]))
  assert.ok(html.includes('<title>QuantLab · 期权事件回放</title>'))
  assert.ok(html.includes('<div id="app">等待回放数据</div>'))
})

test('all generated rows, including CANCEL and both reversal directions, agree with QA-02', () => {
  const contracts = readContracts(raw)
  assert.equal(contracts.length,4)
  for (const [i,ref] of expected.entries()) {
    const c = contracts[i]
    assert.deepEqual([c.contract_id,c.market,c.currency,c.contracts,c.terms.multiplier,c.terms.deliverable.qty],
      [ref.id,ref.id.slice(0,2),ref.currency,ref.contracts,ref.multiplier,ref.delivery])
    assert.deepEqual(c.events,ref.events)
  }
})

test('each omitted step and each repeated step rejects the entire report', () => {
  for (const [i,c] of expected.entries()) for (const [j,event] of c.events.entries()) {
    const data = JSON.parse(raw)
    const rows = data.contracts[i].events
    const [removed] = rows.splice(j,1)
    assert.equal(readContracts(JSON.stringify(data)),null,event.event_id)
    rows.splice(j,0,removed,removed)
    assert.equal(readContracts(JSON.stringify(data)),null,event.event_id)
  }
})

test('reject broken scope, units, links, missing amounts and same-length replacement', () => {
  assert.equal(readContracts(raw.slice(0,-1)), null)
  for (const change of [
    data => { data.live_enabled = true },
    data => { data.allow_options = true },
    data => { data.contracts.pop() },
    data => { data.contracts[0].currency = 'HKD' },
    data => { data.contracts[1].terms.deliverable.unit = 'CONTRACT' },
    data => { data.contracts[1].events[4].target = 'US-P/6' },
    data => { data.contracts[3].events[3].reversed_by = null },
    data => { data.contracts[2].events[0].cash_minor = null },
    data => { data.contracts[3].events[7] = data.contracts[3].events[6] },
  ]) {
    const data = JSON.parse(raw)
    change(data)
    assert.equal(readContracts(JSON.stringify(data)),null)
  }
})
