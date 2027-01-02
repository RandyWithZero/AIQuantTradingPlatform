import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'

// Only synthetic state reads. Keep control receipts and real responses untouched.
export function fulfillState(route,snapshot) {
  const read = route.request().headers()['x-state-read']
  assert.match(read,/^[0-9a-f]{32}$/)
  const body = JSON.stringify(snapshot)
  const proof = createHash('sha256').update(read,'ascii').update(body).digest('hex')
  return route.fulfill({contentType:'application/json',headers:{'X-State-Proof':proof},body})
}
