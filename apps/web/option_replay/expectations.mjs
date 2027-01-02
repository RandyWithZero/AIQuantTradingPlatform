// Test-only inputs. Keep the acceptance ledger and copy inventory out of the bundle.
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'

const lines = path => readFileSync(new URL(path, import.meta.url),'utf8')
  .trimEnd().split('\n').slice(1).map(line => line.split('\t'))
export const copy = lines('messages.tsv')
const translations = new Map(copy.map(row => [row[4], row[5]]))
export const messages = locale => key => {
  assert.ok(translations.has(key), key)
  return locale === 'en' ? key : translations.get(key)
}

const reference = lines('../../../tests/acceptance/simulator/markets/vega.tsv')
assert.equal(reference.length, 26)
const puts = [3,1,1,2,2,1,0,0,2]
const specs = [
  ['US-C','USD',100,100,[1,1,1,1]],
  ['US-P','USD',37,75,puts],
  ['HK-C','HKD',50,50,[2,1,1,2]],
  ['HK-P','HKD',40,60,puts],
]

// Before values are the previous QA row's balances, never computed from deltas.
export const expected = specs.map(([id,currency,multiplier,delivery,qty]) => {
  const rows = reference.filter(row => row[0] === id)
  assert.equal(rows.length, qty.length)
  const events = rows.map((row,i) => {
    const [,ccy,event_id,kind,target,at,dc,ds,left,cash,shares] = row
    assert.equal(ccy,currency)
    assert.equal(event_id,id+'/'+(i+1))
    return {
      event_id, kind, at, qty:qty[i], target:target || null,
      reversed_by:kind === 'ASSIGNMENT' && i === 3 ? id+'/5' : null,
      remaining:Number(left), cash_before_minor:i ? Number(rows[i-1][9]) : 300000,
      cash_delta_minor:Number(dc), cash_minor:Number(cash),
      shares_before:i ? Number(rows[i-1][10]) : 0, shares_delta:Number(ds), shares:Number(shares),
    }
  })
  return {id,currency,multiplier,delivery,events,contracts:qty[0]}
})
