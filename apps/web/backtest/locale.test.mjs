import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {zh} from '../src/locale.ts'
import {languageNames, reportText} from './locale.mjs'
import reportZh from './messages.json' with {type:'json'}

const read = file => readFileSync(new URL(file, import.meta.url), 'utf8')
const rows = read('messages.tsv').trimEnd().split('\n').slice(1).map(line => line.split('\t'))
const keys = scope => rows.filter(row => row[0] === scope).map(row => row[4]).sort()

// Same six-column contract and placeholder multiplicity as the global locale suite.
function checkCopy(key, value) {
  const slots = s => (s.match(/\{\w+\}/g) ?? []).sort()
  assert.ok(key.trim() && value.trim())
  assert.deepEqual(slots(value), slots(key))
  assert.doesNotMatch(key, /\p{Script=Han}/u)
  assert.match(value, /\p{Script=Han}/u)
  assert.doesNotMatch(value.replace(/\{\w+\}|LOCAL_SIM/g, ''), /[a-zA-Z{}]/)
}

test('report dictionary and shared keys match the screen inventory in both directions', () => {
  assert.deepEqual(keys('report'), Object.keys(reportZh).sort())
  assert.deepEqual(keys('shared'), ['HK stocks','LOCAL_SIM · Synthetic sample','Language',
    'Language preference cannot be saved','Not run','Read only','US stocks'])
  for (const row of rows) {
    assert.equal(row.length, 6)
    assert.ok(row.every(field => field.trim()))
    const [scope,,,,key,expected] = row
    assert.equal(scope, Object.hasOwn(zh,key) ? 'shared' : 'report')
    checkCopy(key, reportText('zh-CN',key))
    assert.equal(reportText('zh-CN',key), expected)
    assert.equal(reportText('en',key), key)
  }
  assert.deepEqual(languageNames, {'zh-CN':'简体中文', en:'English'})
  const app = read('app.jsx')
  assert.doesNotMatch(app, /\p{Script=Han}|\blabel\(/u)
  for (const [,key] of app.matchAll(/\bt\('([^']+)'\)/g))
    assert.ok(rows.some(row => row[4] === key), key)
})

test('reject missing keys, empty strings, lost or duplicate slots and mixed prose', () => {
  for (const locale of ['en','zh-CN']) assert.throws(() => reportText(locale,'Absent'), RangeError)
  for (const value of [' ', '晚一毫秒','晚 {ms} 毫秒','晚 {delay} {delay} 毫秒','晚 {delay} ms'])
    assert.throws(() => checkCopy('{delay} ms late', value), assert.AssertionError)
  assert.throws(() => checkCopy('Buy 买入','买入'), assert.AssertionError)
})
