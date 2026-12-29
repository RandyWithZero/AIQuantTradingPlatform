import assert from 'node:assert/strict'
import test from 'node:test'
import {controller} from './control.mjs'
import {hundredths,readState,permitted,validConfig} from './state.mjs'

function snapshot(status='PAUSED') {
  const at = '2026-03-09T13:30:00.000Z'
  const buy = {strategy:'demo',order_id:'one',route:'US-S',currency:'USD',at,qty:1,price_minor:100}
  return {
    status,environment:'SIMULATOR',account_id:'A',live_enabled:false,allow_options:false,
    allowed_actions:['configure','start','pause','stop'],
    config:{strategy:'demo',model:'offline',route:'US-S',qty:1,max_shares:2,
      max_order_minor:5000,stop_loss_bps:500},
    accounts:[{currency:'USD',cash_minor:999900,shares:1},{currency:'HKD',cash_minor:1000000,shares:0}],
    quotes:[{route:'US-S',at,price_minor:100}],
    orders:[{...buy,status:'FILLED',reason:null}],
    fills:[{...buy,execution_id:'one-fill',fee_minor:0}],
    metrics:[{strategy:'demo',currency:'USD',net_minor:0,fees_minor:0,return_bps:0,
      win_rate_bps:null,max_drawdown_bps:0}], logs:[],
  }
}

test('keep cents and basis points exact, including real zero and missing observations',() => {
  assert.deepEqual([0,1,-10,500,null].map(hundredths),['0.00','0.01','−0.10','5.00','—'])
  assert.throws(() => hundredths(undefined))
  const data = snapshot()
  assert.equal(readState(data).metrics[0].win_rate_bps,null)
  data.fills[0].currency = 'HKD'
  assert.throws(() => readState(data))
  data.fills = []
  data.accounts[1].currency = 'USD'
  assert.throws(() => readState(data))
})

test('missing scope, wrong switches, unauthorized controls and stopped runs fail closed',() => {
  for (const change of [{environment:'other'},{account_id:'B'},{live_enabled:true},{allow_options:true},
    {allowed_actions:undefined},{allowed_actions:['invalid']},{logs:undefined}])
    assert.throws(() => readState({...snapshot(),...change}))
  assert.equal(permitted({...snapshot(),allowed_actions:[]},'start'),false)
  for (const action of ['start','stop','configure','pause'])
    assert.equal(permitted(snapshot('STOPPED'),action),false)
})

test('no duplicate start or stale success after an emergency stop',async () => {
  let latest,finish
  const seen = []
  const desk = controller(async command => {
    if (!command) return snapshot()
    seen.push(command.action)
    if (command.action === 'start') return new Promise(resolve => {finish=resolve})
    return snapshot('STOPPED')
  },state => {latest=state})
  await desk.update()
  const previous = desk.update({action:'start'})
  assert.equal(latest.outcome,'pending')
  await desk.update({action:'start'})
  await desk.update({action:'stop'})
  finish(snapshot('RUNNING'))
  await previous
  assert.deepEqual(seen,['start','stop'])
  assert.equal(latest.action,'stop')
  assert.equal(latest.outcome,'confirmed')
  assert.equal(latest.data.status,'STOPPED')
})

test('a missing acknowledgement cannot become success via a later poll',async () => {
  let latest,count=0
  const desk = controller(async command => {
    if (command) { count++; throw new Error('offline') }
    return snapshot(count ? 'STOPPED' : 'RUNNING')
  },state => {latest=state})
  await desk.update()
  await desk.update({action:'stop'})
  assert.equal(latest.data,null)
  assert.equal(latest.outcome,'unknown')
  await desk.update()
  assert.equal(latest.data.status,'STOPPED')
  assert.equal(latest.outcome,'unknown')
  assert.equal(count,1)
})

test('hide clears values and a late poll cannot restore them',async () => {
  let latest,finish
  const desk = controller(() => new Promise(resolve => {finish=resolve}),state => {latest=state})
  const read = desk.update()
  desk.suspend()
  finish(snapshot())
  await read
  assert.equal(latest.data,null)
})

test('preserve risk inputs and enforce the configured market lot and threshold',() => {
  const config = {...snapshot().config,route:'HK-S',qty:200,min_move_bps:102}
  assert.equal(validConfig(config),true)
  assert.equal(validConfig({...config,qty:10}),false)
  assert.equal(validConfig({...config,min_move_bps:-1}),false)
  assert.equal(validConfig({...config,route:'HK-C'}),false)
})

test('permission loss on pause clears the old ledger and blocks further commands',async () => {
  let latest,count=0
  const desk = controller(async command => {
    if (!command) return snapshot('RUNNING')
    count++
    throw new Error('denied')
  },state => {latest=state})
  await desk.update()
  await desk.update({action:'pause'})
  assert.equal(latest.outcome,'denied')
  assert.equal(latest.data,null)
  await desk.update({action:'start'})
  assert.equal(count,1)
})
