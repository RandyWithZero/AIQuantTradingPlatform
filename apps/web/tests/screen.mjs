import assert from 'node:assert/strict'
import {messages} from './messages.mjs'

// Fixed screen oracle, independent of the renderer and the JSON response.
const zero = ['100.00','0.00','0.00','100.00','0 shares','0','Accepted']
const partial = ['960.00','12.34','900.00','60.00','4 shares','1','Partially filled']
const expected = {
  Z1:zero,
  Z2:['0.00','0.00','0.00','0.00','10 shares','2','Filled'],
  Z3:['100.00','Not provided',...zero.slice(2)],
  P1:partial, P2:partial, H2:partial,
}

export function snapshot(id, locale, view, label='Verified synthetic snapshot') {
  const t = messages(locale)
  const en = locale === 'en'
  const [usd,hkd,available,reserved,qty,batches,phase] = expected[id]
  assert.equal(view.status,t(label),id)
  assert.deepEqual(view.books,[t('Account values')],id)
  const labels = en
    ? ['USD cash','HKD cash','USD available','USD reserved','Instrument','Quantity','Booking batches','Ledger status']
    : ['USD 现金余额','HKD 现金余额','USD 可用资金','USD 预留资金','产品标识','数量','入账批次','账本状态']
  assert.deepEqual(view.fields.map(([label]) => label),labels,id)
  const values = view.fields.map(([,value]) => value)
  assert.deepEqual([values[0],values[2],values[3]],[usd,available,reserved],id)
  assert.equal(values[1],id === 'Z3' && !en ? '未提供' : hkd,id+' HKD')
  assert.equal(values[4],'SYNTH',id)
  assert.deepEqual(values[5].split(' '),[qty.split(' ')[0],en ? 'shares' : '股'],id)
  assert.equal(values[6],batches,id)
  assert.equal(values[7],t(phase),id)
  assert.deepEqual(view.alerts,id === 'H2'
    ? [en ? 'Hold reason · NEEDS_REVIEW' : '暂挂原因 · NEEDS_REVIEW'] : [],id+' alerts')
  assert.equal(view.text.split('NEEDS_REVIEW').length-1,id === 'H2' ? 1 : 0,id)
  assert.match(view.text,en ? /FX time unknown · No combined valuation/ : /汇率时点未知 · 无合并估值/,id)
}

export function cleared(id, locale, label, view) {
  assert.deepEqual(view.books,[],id)
  assert.deepEqual(view.fields,[],id)
  assert.deepEqual(view.alerts,[],id)
  assert.equal(view.status,messages(locale)(label),id)
  // textContent joins adjacent blocks, so an amount can end immediately before USD.
  assert.doesNotMatch(view.text,
    /SYNTH|\d+\.\d{2}|\d+ shares|NEEDS_REVIEW|Partially filled|Hold reason|Booking batches|FORBIDDEN|部分成交|暂挂原因|入账批次|\d+ 股|Not provided|未提供|Account values|账户数据/,id)
  assert.equal(view.text.split('HOLD').length-1,label === 'HOLD · Read failed' ? 1 : 0,id+' HOLD')
  if (label === 'HOLD · Read failed') assert.doesNotMatch(view.text,/Read denied|拒绝读取/,id)
  if (label === 'Read denied') assert.doesNotMatch(view.text,/Read failed|读取失败/,id)
}
