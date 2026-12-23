import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'

export const rows = readFileSync('tests/messages.tsv','utf8').trimEnd().split('\n').slice(1)
  .map(line => line.split('\t'))
const expected = new Map(rows.map(([, , , , key, value]) => [key,value]))
export function messages(locale) {
  return key => {
    assert.ok(expected.has(key), 'Missing screen expectation for '+key)
    return locale === 'en' ? key : expected.get(key)
  }
}
