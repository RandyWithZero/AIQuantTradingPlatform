import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {zh} from '../src/locale.ts'
import {languageNames} from '../backtest/locale.mjs'
import report from '../backtest/messages.json' with {type:'json'}
import local from './messages.json' with {type:'json'}
import {overnightText} from './locale.mjs'

const read = file => readFileSync(new URL(file,import.meta.url),'utf8')
const rows = read('messages.tsv').trimEnd().split('\n').slice(1).map(line => line.split('\t'))

test('check both directions of the six-column inventory including shared stock labels', () => {
  const keys = new Set(rows.map(r => r[4]))
  assert.equal(rows.length,keys.size)
  assert.deepEqual(rows.filter(r => r[0] === 'overnight').map(r => r[4]).sort(),Object.keys(local).sort())
  for (const row of rows) {
    const [scope,,,,key,value] = row
    assert.equal(row.length,6)
    assert.ok(row.every(s => s.trim()))
    assert.equal(scope,Object.hasOwn(zh,key) ? 'shared' : Object.hasOwn(report,key) ? 'report' : 'overnight')
    assert.equal(overnightText('zh-CN',key),value)
    assert.equal(overnightText('en',key),key)
    assert.doesNotMatch(key,/\p{Script=Han}/u)
    assert.match(value,/\p{Script=Han}/u)
    assert.doesNotMatch(value.replace('LOCAL_SIM',''),/[a-zA-Z{}]/)
  }
  const app = read('app.jsx')
  assert.doesNotMatch(app,/\p{Script=Han}/u)
  for (const [,key] of app.matchAll(/\bt\('([^']+)'\)/g)) assert.ok(keys.has(key),key)
  for (const key of ['Report not loaded','US stocks','HK stocks']) assert.ok(keys.has(key))
  assert.deepEqual(languageNames,{'zh-CN':'简体中文',en:'English'})
  for (const locale of ['zh-CN','en']) assert.throws(() => overnightText(locale,'Absent'),RangeError)
})
