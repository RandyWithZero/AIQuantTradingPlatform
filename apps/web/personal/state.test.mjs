import assert from 'node:assert/strict'
import test from 'node:test'
import {controller} from './control.mjs'
import {accountView,confirmed,hundredths,metricRow,readState,permitted,stoppedLabel,validConfig} from './state.mjs'

const zh = (_,cn) => cn
const en = english => english

function snapshot(status='PAUSED') {
  const at = '2026-03-09T13:30:00.000Z'
  const buy = {strategy:'demo',order_id:'one',route:'US-S',currency:'USD',at,qty:1,price_minor:100}
  return {
    status,stop_reason:null,valuation_invalid:false,
    environment:'SIMULATOR',account_id:'A',live_enabled:false,allow_options:false,
    allowed_actions:['configure','start','pause','stop'],
    config:{strategy:'demo',model:'offline',route:'US-S',qty:1,max_shares:2,
      max_order_minor:5000,stop_loss_bps:500},
    accounts:[{currency:'USD',cash_minor:999900,reserved_minor:0,shares:1},
      {currency:'HKD',cash_minor:1000000,reserved_minor:0,shares:0}],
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
  for (const t of [zh,en]) assert.deepEqual(metricRow(data.metrics[0],t),
    ['demo','USD','0.00','0.00%','0.00','—','0.00%'])
  data.fills[0].currency = 'HKD'
  assert.throws(() => readState(data))
  data.fills = []
  data.accounts[1].currency = 'USD'
  assert.throws(() => readState(data))
})

function bought() {
  const data = snapshot('RUNNING')
  data.allowed_actions = ['pause','stop']
  Object.assign(data.config,{qty:10,max_shares:200,max_order_minor:500000})
  Object.assign(data.accounts[0],{shares:10,cash_minor:989900})
  data.quotes[0].price_minor = 1000
  for (const row of [...data.orders,...data.fills]) Object.assign(row,{qty:10,price_minor:1000})
  data.fills[0].fee_minor = 100
  Object.assign(data.metrics[0],{net_minor:-100,return_bps:-1,max_drawdown_bps:1,fees_minor:100})
  return data
}

test('five shares at the second mark break even after fees, including the reopened snapshot',() => {
  const data = bought()
  data.config.qty = data.orders[0].qty = data.fills[0].qty = 5
  Object.assign(data.accounts[0],{shares:5,cash_minor:994900})
  data.quotes.push({route:'US-S',at:'2026-03-09T13:30:01.000Z',price_minor:1020})
  Object.assign(data.metrics[0],{net_minor:0,return_bps:0})
  const paused = {...data,status:'PAUSED',allowed_actions:['configure','start','stop']}
  for (const frame of [paused,data]) {
    const state = readState(frame)
    for (const t of [zh,en]) {
      assert.deepEqual(metricRow(state.metrics[0],t),['demo','USD','0.00','0.00%','1.00','—','0.01%'])
      const view = accountView(state.accounts[0],state,t)
      assert.equal(view.asOf,'2026-03-09T13:30:01.000Z')
      assert.equal(view.timeLabel,t === zh ? '报价截至' : 'Quote as of')
      assert.equal(view.warning,null)
    }
  }
})

test('a bad quote replaces the prior valuation even on a fresh read after restart',async () => {
  let latest
  const before = bought()
  const review = bought()
  review.status = 'REVIEW'
  review.valuation_invalid = true
  review.allowed_actions = []
  review.logs = [{code:'INVALID_QUOTE',at:'2026-03-09T14:00:00.000Z'}]
  Object.assign(review.metrics[0],{net_minor:null,return_bps:null,max_drawdown_bps:null})
  const frames = [before,review]
  const paint = state => {latest=state.data}
  const desk = controller(async () => frames.shift(),paint)
  await desk.update()
  assert.deepEqual(metricRow(latest.metrics[0],en),['demo','USD','−1.00','−0.01%','1.00','—','0.01%'])
  const reopened = controller(async () => JSON.parse(JSON.stringify(review)),paint)
  for (const reader of [desk,reopened]) {
    await reader.update()
    assert.equal(latest.status,'REVIEW')
    assert.equal(permitted(latest,'start'),false)
    assert.deepEqual(latest.fills,before.fills)
    assert.deepEqual(latest.orders,before.orders)
    assert.deepEqual(latest.quotes,before.quotes)
    for (const [t,unknown] of [[zh,'未知'],[en,'Unknown']]) {
      assert.deepEqual(metricRow(latest.metrics[0],t),['demo','USD',unknown,unknown,'1.00','—',unknown])
      const book = accountView(latest.accounts[0],latest,t)
      assert.deepEqual(book.fields.map(([,value]) => value),['9899.00','0.00',10,'10.00'])
      assert.equal(book.asOf,'2026-03-09T13:30:00.000Z')
      assert.equal(book.timeLabel,t === zh ? '末次估值截至' : 'Last valuation as of')
      assert.ok(book.warning)
      assert.equal(accountView(latest.accounts[1],latest,t).asOf,undefined)
    }
  }
  for (const field of ['net_minor','return_bps','max_drawdown_bps']) {
    const stale = {...review.metrics[0],[field]:before.metrics[0][field]}
    assert.throws(() => readState({...review,metrics:[stale]}),/valuation/)
  }
})

test('HK bad quote keeps the HK mark only, and a non-price review retains booked metrics',() => {
  const data = bought()
  const at = '2026-03-09T05:00:00.000Z'
  Object.assign(data,{status:'REVIEW',allowed_actions:[]})
  Object.assign(data.config,{route:'HK-S',qty:200})
  Object.assign(data.accounts[0],{shares:0,cash_minor:1000000})
  Object.assign(data.accounts[1],{shares:200,cash_minor:599900})
  data.quotes = [{route:'HK-S',at,price_minor:2000}]
  for (const row of [...data.orders,...data.fills])
    Object.assign(row,{route:'HK-S',currency:'HKD',at,price_minor:2000,qty:200})
  const [metric] = data.metrics
  metric.currency = 'HKD'
  assert.deepEqual(metricRow(readState(data).metrics[0],en),
    ['demo','HKD','−1.00','−0.01%','1.00','—','0.01%'])
  data.valuation_invalid = true
  Object.assign(metric,{net_minor:null,return_bps:null,max_drawdown_bps:null})
  for (const [t,unknown] of [[en,'Unknown'],[zh,'未知']]) {
    assert.deepEqual(metricRow(readState(data).metrics[0],t),['demo','HKD',unknown,unknown,'1.00','—',unknown])
    const hk = accountView(data.accounts[1],data,t)
    assert.deepEqual(hk.fields.map(([,value]) => value),['5999.00','0.00',200,'20.00'])
    assert.equal(hk.asOf,at)
    assert.equal(accountView(data.accounts[0],data,t).asOf,undefined)
  }
})

test('unresolved opening keeps reserved cash inside the total without a fill or a mark',() => {
  for (const status of ['READY','ATTEMPTED']) {
    const pending = bought()
    Object.assign(pending,{status:'REVIEW',allowed_actions:[],fills:[],quotes:[],metrics:[]})
    pending.orders[0].status = status
    Object.assign(pending.accounts[0],{cash_minor:1000000,reserved_minor:10000,shares:0})
    const data = readState(pending)
    for (const t of [zh,en]) {
      const [us,hk] = data.accounts.map(a => accountView(a,data,t))
      assert.deepEqual(us.fields.slice(0,2),t === zh ?
        [['总现金','10000.00'],['其中预留','100.00']] :
        [['Total cash','10000.00'],['Of which reserved','100.00']])
      assert.deepEqual(hk.fields.map(([,value]) => value),['10000.00','0.00',0,'—'])
      assert.equal(us.asOf,undefined)
      assert.equal(us.warning,null)
    }
    assert.equal(permitted(data,'start'),false)
  }
})

function stopped(reason) {
  const data = bought()
  data.status = 'STOPPED'
  data.stop_reason = reason
  data.allowed_actions = []
  return data
}

test('stop cause and open position survive reconciliation, an automatic stop cannot confirm a manual one',() => {
  for (const [reason,cn,english] of [
    ['STOP','已手动急停','Manual emergency stop'],
    ['STOP_LOSS','已止损停机','Stop-loss halt'],
    [null,'已停机 · 原因未知','Stopped · reason unknown'],
  ]) {
    const data = stopped(reason)
    for (const restart of [false,true]) {
      if (restart) data.logs.push({code:'RECONCILED',at:'2026-03-09T14:01:00.000Z'})
      assert.equal(confirmed(readState(data),{action:'stop'}),reason === 'STOP')
      for (const [t,label] of [[zh,cn],[en,english]]) {
        assert.equal(stoppedLabel(data,t),label)
        const book = accountView(data.accounts[0],data,t)
        assert.equal(book.asOf,data.quotes[0].at)
        assert.equal(book.warning,t === zh ? '尚未平仓，估值已停止。止损阈值不保证损失上限。' :
          'Position still open. Valuation has stopped. A stop-loss threshold does not cap losses.')
        assert.equal(accountView(data.accounts[1],data,t).warning,null)
      }
    }
  }
})

test('tightened stop at the final mark reports a stop, never a successful resume or a new quote',async () => {
  const terminal = stopped('STOP_LOSS')
  const at = '2026-03-09T13:30:04.000Z'
  terminal.quotes = [1000,1020,990,950,940].map((price_minor,i) =>
    ({route:'US-S',at:'2026-03-09T13:30:0'+i+'.000Z',price_minor}))
  Object.assign(terminal.metrics[0],{net_minor:-700,return_bps:-7,max_drawdown_bps:8})
  const paused = {...terminal,status:'PAUSED',stop_reason:null,allowed_actions:['configure','start','stop']}
  const frames = [{...paused,config:{...paused.config,stop_loss_bps:700}},paused,terminal,terminal]
  let latest
  const desk = controller(async () => frames.shift(),state => {latest=state})
  await desk.update()
  await desk.update({action:'configure',config:paused.config})
  assert.equal(latest.outcome,'confirmed')
  await desk.update({action:'start'})
  assert.equal(latest.outcome,'halted')
  assert.equal(stoppedLabel(latest.data,zh),'已止损停机')
  await desk.update()
  const book = accountView(latest.data.accounts[0],latest.data,en)
  assert.equal(book.asOf,at)
  assert.equal(book.fields[3][1],'9.40')
  assert.ok(book.warning)
  assert.equal(permitted(latest.data,'start'),false)
})

test('missing or inconsistent reserves clear the account instead of showing zero',async () => {
  for (const value of [undefined,null,-1,false,'0',0.5,1000001]) {
    const bad = bought()
    bad.accounts[1].reserved_minor = value
    const frames = [bought(),bad]
    let latest
    const desk = controller(async () => frames.shift(),state => {latest=state})
    await desk.update()
    assert.ok(latest.data)
    await desk.update()
    assert.equal(latest.data,null)
    assert.equal(latest.outcome,'unknown')
  }
})

test('missing scope, wrong switches, unauthorized controls and stopped runs fail closed',() => {
  for (const change of [{environment:'other'},{account_id:'B'},{live_enabled:true},{allow_options:true},
    {allowed_actions:undefined},{allowed_actions:['invalid']},{logs:undefined},
    {valuation_invalid:undefined},{valuation_invalid:true},{stop_reason:'STOP_LOSS'},{stop_reason:undefined}])
    assert.throws(() => readState({...snapshot(),...change}))
  assert.equal(permitted({...snapshot(),allowed_actions:[]},'start'),false)
  for (const action of ['start','stop','configure','pause'])
    assert.equal(permitted(snapshot('STOPPED'),action),false)
})

test('a contradictory STOP receipt stays unverified in both languages and blocks controls',async () => {
  let latest
  const inconsistent = {...stopped('STOP'),allowed_actions:['start']}
  const polled = {...stopped('STOP'),allowed_actions:['start'],
    logs:[{code:'RECONCILED',at:'2026-03-09T14:01:00.000Z'}]}
  const frames = [bought(),inconsistent,polled]
  const requests = []
  const sent = []
  const desk = controller(async command => {
    requests.push(command ? 'POST '+command.action : 'GET')
    if (command) sent.push(command.action)
    return frames.shift()
  },state => {latest=state})
  await desk.update()
  assert.deepEqual(requests,['GET'])
  for (const command of [{action:'stop'},undefined]) {
    await desk.update(command)
    assert.equal(latest.action,'stop')
    assert.equal(latest.outcome,'unknown')
    assert.equal(stoppedLabel(latest.data,zh),'状态不一致，急停未核实')
    assert.equal(stoppedLabel(latest.data,en),'Inconsistent state · emergency stop unverified')
    for (const action of ['start','configure','pause','stop']) {
      assert.equal(permitted(latest.data,action),false)
      await desk.update({action,config:latest.data.config})
    }
    assert.deepEqual(sent,['stop'])
    assert.deepEqual(requests,command ? ['GET','POST stop'] : ['GET','POST stop','GET'])
    assert.deepEqual(latest.data.logs,command ? [] : [{code:'RECONCILED',at:'2026-03-09T14:01:00.000Z'}])
  }
})

test('no duplicate start or stale success after an emergency stop',async () => {
  let latest,finish
  const seen = []
  const desk = controller(async command => {
    if (!command) return snapshot()
    seen.push(command.action)
    if (command.action === 'start') return new Promise(resolve => {finish=resolve})
    return stopped('STOP')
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
    return count ? stopped('STOP') : snapshot('RUNNING')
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
