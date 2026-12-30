import assert from 'node:assert/strict'
import test from 'node:test'
import {reportReader,reportRows} from './broker-reports.mjs'

function sample() {
  const stocks = [
    {contract_id:'US-S',instrument_id:'SYNTH',currency:'USD',match_status:'MATCHED',
      limit_minor:1001,fill_price_minor:1000,filled_shares:10,position_shares:17,fee_minor:125},
    {contract_id:'HK-S',instrument_id:'HK_SYNTH',currency:'HKD',match_status:'MATCHED',
      limit_minor:2005,fill_price_minor:2000,filled_shares:200,position_shares:300,fee_minor:230},
  ]
  const options = [
    ['US-C','SYNTH-C10','USD',1,100,100,100],
    ['US-P','SYNTH-P12A','USD',3,37,75,225],
    ['HK-C','HK_SYNTH-C20','HKD',2,50,50,100],
    ['HK-P','HK_SYNTH-P18A','HKD',3,40,60,180],
  ].map(([contract_id,instrument_id,currency,contracts,multiplier,shares_per_contract,deliverable_shares]) =>
    ({contract_id,instrument_id,currency,contracts,multiplier,shares_per_contract,deliverable_shares,
      status:'OPTIONS_DISABLED'}))
  return {synthetic:true,connected:false,live_enabled:false,allow_options:false,
    sources:['IBKR','TIGER'].map(source => structuredClone({source,stocks,options}))}
}

test('select by source and contract, keeping fills, positions, pricing and delivery separate',() => {
  const data = sample()
  // Both real fixtures match. Vary only the second source here to detect aliasing.
  const tiger = data.sources[1]
  Object.assign(tiger.stocks[0],{limit_minor:1012,fill_price_minor:1009,fee_minor:0,position_shares:0})
  Object.assign(tiger.options[1],{contracts:2,deliverable_shares:150})
  tiger.options.reverse()
  data.sources.reverse()
  const {IBKR,TIGER} = reportRows(data)
  assert.deepEqual(IBKR.stocks,[
    ['US-S','SYNTH','USD','MATCHED','10.01','10.00',10,17,'1.25'],
    ['HK-S','HK_SYNTH','HKD','MATCHED','20.05','20.00',200,300,'2.30'],
  ])
  assert.deepEqual(TIGER.stocks[0],['US-S','SYNTH','USD','MATCHED','10.12','10.09',10,0,'0.00'])
  assert.deepEqual(IBKR.options[1],['US-P','SYNTH-P12A','USD',3,37,75,225])
  assert.deepEqual(TIGER.options[1],['US-P','SYNTH-P12A','USD',2,37,75,150])
  assert.deepEqual(TIGER.options[3],['HK-P','HK_SYNTH-P18A','HKD',3,40,60,180])
})

async function checkCleared(change) {
  let data = sample()
  const frames = []
  const reader = reportReader(frame => frames.push(frame),async () => data)
  await reader.load()
  assert.ok(frames[1].reports.IBKR && frames[1].reports.TIGER)
  data = sample()
  change(data)
  const refresh = reader.load()
  assert.deepEqual(frames[2],{pending:true})
  await refresh
  assert.deepEqual(frames.slice(2),[{pending:true},{failed:true}])
  data = sample()
  // A cached copy of the first success must not satisfy the recovery check.
  data.sources[0].stocks[0].fill_price_minor = 999
  await reader.load()
  assert.deepEqual(frames.slice(4),[{pending:true},{reports:reportRows(data)}])
  assert.equal(frames[5].reports.IBKR.stocks[0][5],'9.99')
}

test('both sources accept at-limit BUY fills and clear the batch on a single stock conflict',async () => {
  for (const [index,group] of sample().sources.entries()) {
    for (const [i,row] of group.stocks.entries()) {
      const equal = sample()
      equal.sources[index].stocks[i].fill_price_minor = row.limit_minor
      const values = reportRows(equal)[group.source].stocks[i]
      assert.equal(values[5],i === 0 ? '10.01' : '20.05')
      const tick = i === 0 ? 1 : 5
      for (const patch of [
        {match_status:'UNMATCHED'},{match_status:true},{instrument_id:group.stocks[1-i].instrument_id},
        {side:'SELL'},{source:group.source === 'IBKR' ? 'TIGER' : 'IBKR'},
        {fill_price_minor:row.limit_minor+tick},{limit_minor:row.fill_price_minor-tick},
        {limit_minor:null},{limit_minor:1_000_000_000},{limit_minor:String(row.limit_minor)},
        {fill_price_minor:0},{fill_price_minor:row.fill_price_minor-0.5},
      ]) await checkCleared(data => Object.assign(data.sources[index].stocks[i],patch))
    }
    for (const patch of [{limit_minor:2001},{fill_price_minor:1999},{filled_shares:201},{position_shares:301}])
      await checkCleared(data => Object.assign(data.sources[index].stocks[1],patch))
  }
})

test('missing fields and wrong currencies clear both sources before any selection',async () => {
  for (const [index,group] of sample().sources.entries()) {
    for (const kind of ['stocks','options']) {
      for (const [i,row] of group[kind].entries()) {
        await checkCleared(data => data.sources[index][kind].splice(i,1))
        for (const key of Object.keys(row))
          await checkCleared(data => delete data.sources[index][kind][i][key])
        await checkCleared(data => {
          data.sources[index][kind][i].currency = row.currency === 'USD' ? 'HKD' : 'USD'
        })
      }
    }
  }
})

test('reject unsafe scope, duplicate routes, wrong units and inconsistent delivery as a whole',async () => {
  for (const key of ['synthetic','connected','live_enabled','allow_options']) {
    await checkCleared(data => delete data[key])
    await checkCleared(data => { data[key] = !data[key] })
  }
  await checkCleared(data => data.sources.pop())
  await checkCleared(data => { data.sources[1].source = 'IBKR' })
  await checkCleared(({sources:[group]}) => { group.stocks[0] = group.stocks[1] })
  await checkCleared(({sources:[group]}) => { group.stocks[1].fee_minor = null })
  for (const patch of [{contracts:false},{multiplier:75},{shares_per_contract:37,deliverable_shares:111},
    {deliverable_shares:111},{status:'FILLED'},{instrument_id:'HK_SYNTH-P18A'}])
    await checkCleared(data => Object.assign(data.sources[1].options[1],patch))
})

test('no retry or stale repaint on read failure, repeated click or unmount',async () => {
  const frames = []
  let calls = 0
  const reader = reportReader(frame => frames.push(frame),async () => {
    if (++calls === 2) throw new Error('unavailable')
    return sample()
  })
  await Promise.all([reader.load(),reader.load()])
  assert.equal(calls,1)
  await reader.load()
  assert.equal(calls,2)
  assert.deepEqual(frames.slice(2),[{pending:true},{failed:true}])
  const late = reader.load()
  reader.cancel()
  await late
  assert.deepEqual(frames.slice(4),[{pending:true}])
})
