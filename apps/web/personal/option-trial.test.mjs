import assert from 'node:assert/strict'
import test from 'node:test'
import {readTrial} from './option-trial.mjs'

function sample(outcome,count,entry_minor=null,exit_minor=null) {
  const open = entry_minor !== null && exit_minor === null
  const fees_minor = open ? 100 : exit_minor === null ? 0 : 200
  const cash_minor = 1000000 + ((exit_minor ?? 0) - (entry_minor ?? 0))*37 - fees_minor
  const totals = {cash_minor,fees_minor,net_minor:open ? null : cash_minor-1000000}
  const quote_ids = Array.from({length:count},(_,i) => 'US-P/2026-03-09T13:35:0'+i+'.000Z')
  return {environment:'SIMULATOR',account_id:'A',live_enabled:false,allow_options:false,status:'OPTIONS_DISABLED',
    route:'US-P',currency:'USD',multiplier:37,shares_per_contract:75,initial_cash_minor:1000000,
    segments:[{session:count ? ['2026-03-09','09:35'] : null,quote_ids,outcome,entry_minor,exit_minor,...totals}],
    open_contracts:Number(open),...totals}
}

test('trial separates no trade, open and closed outcomes',() => {
  for (const data of [sample('INSUFFICIENT_DATA',0),sample('INSUFFICIENT_DATA',1),sample('NOT_TRIGGERED',2),
    sample('NO_ENTRY',2),sample('INSUFFICIENT_CASH',3),sample('OPEN',3,130),
    sample('CLOSED',4,130,125)]) {
    assert.equal(readTrial(data,'US-P'),data)
  }
  const open = sample('OPEN',3,130)
  assert.throws(() => readTrial({...open,net_minor:0},'US-P'))
  open.segments[0].net_minor = 0
  assert.throws(() => readTrial(open,'US-P'))
})

test('trial rejects unsafe scope, wrong units, quote binding, price ticks and inconsistent totals',() => {
  const data = sample('CLOSED',4,130,125)
  for (const change of [{environment:'LIVE'},{account_id:'B'},{live_enabled:true},{allow_options:true},
    {status:'ENABLED'},{currency:'HKD'},{multiplier:75},{shares_per_contract:37},{open_contracts:1},
    {net_minor:385},{fees_minor:100},{cash_minor:999616},{segments:[]}]) {
    assert.throws(() => readTrial({...data,...change},'US-P'))
  }
  assert.throws(() => readTrial(data,'US-C'))
  assert.throws(() => readTrial(sample('CLOSED',4,131,126),'US-P'))
  const segment = data.segments[0]
  for (const change of [{net_minor:0},{fees_minor:100},{cash_minor:999616},{outcome:'OPEN'},
    {quote_ids:segment.quote_ids.map(id => id.replace('US-P','US-C'))}]) {
    assert.throws(() => readTrial({...data,segments:[{...segment,...change}]},'US-P'))
  }
})

test('trial binds every HK-P quote to the reported local session',() => {
  // Audit HK-P-repro.txt: the only change to the service response is the session start.
  const totals = {cash_minor:999880,fees_minor:200,net_minor:-120}
  const data = {environment:'SIMULATOR',account_id:'A',live_enabled:false,allow_options:false,
    initial_cash_minor:1000000,route:'HK-P',currency:'HKD',multiplier:40,shares_per_contract:60,
    segments:[{session:['2026-03-09','13:05'],
      quote_ids:[0,1,2,3].map(i => 'HK-P/2026-03-09T05:05:0'+i+'.000Z'),
      outcome:'CLOSED',entry_minor:124,exit_minor:126,...totals}],
    ...totals,open_contracts:0,status:'OPTIONS_DISABLED'}
  const read = () => readTrial(data,'HK-P')
  assert.equal(read(),data)
  const row = data.segments[0]
  const afternoon = structuredClone(row)
  row.session[1] = '09:35'
  assert.throws(read,/Invalid option trial/)
  row.session = ['2026-03-20','13:05']
  assert.throws(read,/Invalid option trial/)

  row.session = ['2026-03-09','09:35']
  row.quote_ids = [0,1,2,3].map(i => 'HK-P/2026-03-09T01:35:0'+i+'.000Z')
  assert.equal(read(),data)
  for (const time of ['03:55','05:05']) {
    row.quote_ids[3] = 'HK-P/2026-03-09T'+time+':00.000Z'
    assert.throws(read,/Invalid option trial/)
  }
  row.quote_ids[3] = 'HK-P/2026-03-09T03:54:59.999Z'
  afternoon.cash_minor = data.cash_minor = 999760
  data.fees_minor = 400
  data.net_minor = -240
  data.segments.push(afternoon)
  assert.equal(read(),data)
  afternoon.quote_ids[3] = 'HK-P/2026-03-10T01:35:00.000Z'
  assert.throws(read,/Invalid option trial/)
})

test('trial uses New York DST, half-day close and the contract cutoff',() => {
  function read(day,time) {
    const data = sample('INSUFFICIENT_DATA',1)
    Object.assign(data,{route:'US-C',multiplier:100,shares_per_contract:100})
    data.segments[0].session[0] = day
    data.segments[0].quote_ids = ['US-C/'+day+'T'+time+'Z']
    return readTrial(data,'US-C')
  }
  assert.ok(read('2026-03-06','14:35:00.000'))
  assert.throws(() => read('2026-03-06','13:35:00.000'))
  assert.ok(read('2026-03-09','13:35:00.000'))
  assert.ok(read('2026-03-10','16:54:59.999'))
  assert.throws(() => read('2026-03-10','16:55:00.000'))
  assert.throws(() => read('2026-03-11','13:35:00.000'))
  assert.throws(() => read('2026-03-12','13:35:00.000'))
  assert.ok(read('2026-03-20','19:44:59.999'))
  assert.throws(() => read('2026-03-20','19:45:00.000'))
})
