import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {readFileSync} from 'node:fs'
import test from 'node:test'
import {languageNames,messages,translator} from './messages.mjs'
import {controller,controlNotice,readNotice,readResponse,request,runStatus} from './control.mjs'
import {confirmedInputs} from './backtest.mjs'
import {exitBasis,exitNotice,exitProblem,exitWarning,orderLabel,reasonLabel} from './exit.mjs'
import {accountView,canApplyConfig,configConversions,configLimits,confirmed,eventLabel,hundredths,integerFieldError,integerInput,
  fillRows,metricRow,readState,permitted,stoppedLabel,validConfig} from './state.mjs'

const zh = translator('zh-CN')
const en = translator('en')
const cashTexts = (data,t) => fillRows(data,t).map(row => row[9])
const warningText = t => t === zh ? '卖出未核实，请核对订单与成交，勿重发。' :
  'Sale unverified. Check orders and fills. Do not resubmit.'

test('all desk labels have explicit keys and both translations',() => {
  const read = file => readFileSync(new URL(file,import.meta.url),'utf8')
  const used = new Set()
  const call = /\bt\(\s*'(\w+)'\s*\)/g
  for (const file of ['app.jsx','shell.jsx','ledger.jsx','backtest.jsx','backtest.mjs','broker-reports.jsx','broker-binding.jsx',
    'option-replay.jsx','option-trial.jsx','strategy-replay.jsx','state.mjs','exit.mjs','control.mjs']) {
    const source = read(file)
    assert.doesNotMatch(source,/\p{Script=Han}/u,file)
    for (const [,key] of source.matchAll(call)) used.add(key)
    assert.doesNotMatch(source.replace(call,''),/\bt\s*\(/,file)
  }
  assert.deepEqual(new Set(Object.keys(messages)),used)
  assert.equal([...read('messages.mjs').matchAll(/^  \w+:\[/gm)].length,used.size)
  assert.deepEqual(languageNames,{'zh-CN':'简体中文',en:'English'})
  for (const key of used) {
    assert.match(zh(key),/\p{Script=Han}/u,key)
    assert.doesNotMatch(en(key),/\p{Script=Han}/u,key)
  }
  assert.deepEqual(['net','backtestNet','closed','backtestClosed'].map(zh),
    ['净盈亏','净收益','完整平仓次数','已平仓笔数'])
  for (const t of [zh,en]) {
    assert.throws(() => t('missingKey'),/Missing personal message/)
    assert.throws(() => t('constructor'),/Missing personal message/)
  }
  assert.throws(() => translator('invalid'),RangeError)
})

test('entry is checked only once and event meanings preserve pending and unknown outcomes',() => {
  assert.equal(zh('openingRule'),'策略仅在首帧行情判定是否开仓。之后切换模型、修改每单股数或信号阈值不会重新触发开仓。')
  assert.equal(en('openingRule'),'The strategy checks for an entry only on the first quote. Changing the model, order size or signal threshold later cannot trigger an entry.')
  for (const [code,chinese,english] of [
    ['CONFIGURE','已应用配置','Settings applied'],
    ['START','已启动自动回放','Automatic replay started'],
    ['PAUSE','已暂停','Paused'],
    ['COMPLETE','回放结束','Replay complete'],
    ['HOLD','本帧无开仓指令','No opening order this frame'],
    ['STOP','记录手动急停','Manual emergency stop recorded'],
    ['STOP_LOSS','触发止损','Stop loss triggered'],
    ['LIMIT_EXCEEDED','已拒绝 · 超过风控限额','Rejected · Risk limit exceeded'],
    ['NO_POSITION','卖出已拒绝 · 当前无持仓','Sale rejected · No shares held'],
    ['INSUFFICIENT_SHARES','卖出已拒绝 · 卖出股数超过持仓','Sale rejected · Quantity exceeds position'],
    ['NO_NEXT_QUOTE','卖出已拒绝 · 没有下一帧报价','Sale rejected · No next quote'],
    ['QUOTE_STALE','行情已过期','Quote expired'],
    ['STALE_QUOTE','行情快照不匹配','Quote snapshot mismatch'],
    ['INVALID_QUOTE','行情无效','Invalid quote'],
    ['INVALID_SIGNAL','信号无效','Invalid signal'],
    ['MODEL_ERROR','离线模型出错','Offline model error'],
    ['READY','买入资金已预留','Funds reserved for purchase'],
    ['ATTEMPTED','买入待确认','Buy awaiting confirmation'],
    ['CONFIRMED','买入待入账','Buy awaiting booking'],
    ['FILLED','买入已入账','Purchase booked'],
    ['EXIT_READY','卖出股数已冻结','Shares reserved for sale'],
    ['EXIT_ATTEMPTED','卖出待确认','Sale awaiting confirmation'],
    ['EXIT_CONFIRMED','卖出待入账','Sale awaiting booking'],
    ['EXIT_FILLED','卖出已入账','Sale booked'],
    ['DUPLICATE','重复回调，未重复入账','Duplicate callback, no new booking'],
    ['PENDING_ORDER','订单未决','Unresolved order'],
    ['UNRESOLVED_ATTEMPT','重启后订单未决，须对账。','Order unresolved after restart. Reconciliation required.'],
    ['REVIEW','等待对账','Reconciliation required'],
    ['RECONCILED','重启对账完成','Restart reconciliation complete'],
    ['NOT_FILLED','未识别事件','Unrecognized event'],
    ['constructor','未识别事件','Unrecognized event'],
  ]) {
    assert.equal(eventLabel(code,zh),chinese,code)
    assert.equal(eventLabel(code,en),english,code)
  }
})

function snapshot(status='PAUSED') {
  const at = '2026-03-09T13:30:00.000Z'
  const buy = {strategy:'demo',order_id:'one',route:'US-S',currency:'USD',at,qty:1,price_minor:100}
  return {
    status,stop_reason:null,valuation_invalid:false,
    environment:'SIMULATOR',account_id:'A',live_enabled:false,allow_options:false,
    allowed_actions:['configure','start','pause','stop'],
    config:{strategy:'demo',model:'offline',route:'US-S',qty:1,max_shares:2,
      max_order_minor:5000,stop_loss_bps:500},
    accounts:[{currency:'USD',cash_minor:999900,reserved_minor:0,shares:1,reserved_shares:0},
      {currency:'HKD',cash_minor:1000000,reserved_minor:0,shares:0,reserved_shares:0}],
    quotes:[{route:'US-S',at,price_minor:100}],
    orders:[{...buy,side:'BUY',status:'FILLED',reason:null}],
    fills:[{...buy,execution_id:'one-fill',fee_minor:0}],
    metrics:[{strategy:'demo',currency:'USD',net_minor:0,fees_minor:0,return_bps:0,
      win_rate_bps:null,max_drawdown_bps:0,realized_minor:0,closed_trades:0}], logs:[],
  }
}

test('keep cents and basis points exact, including real zero and missing observations',() => {
  assert.deepEqual([0,1,-10,500,null].map(hundredths),['0.00','0.01','−0.10','5.00','—'])
  assert.throws(() => hundredths(undefined))
  const data = snapshot()
  assert.equal(readState(data).metrics[0].win_rate_bps,null)
  const [buy] = data.fills // Legacy BUY, one share at 100 cents, zero fee.
  const sale = {...buy,side:'SELL'}
  for (const t of [zh,en]) {
    const out = t === zh ? '流出 ' : 'Outflow '
    const incoming = t === zh ? '流入 ' : 'Inflow '
    assert.deepEqual(fillRows(data,t)[0].slice(5,10),[t === zh ? '买入' : 'Buy',1,'1.00','0.00',out+'−1.00 USD'])
    const fills = [99,100,101].map(fee_minor => ({...sale,fee_minor}))
    fills.push({...sale,qty:3,price_minor:Number.MAX_SAFE_INTEGER})
    assert.deepEqual(cashTexts({fills},t),[incoming+'+0.01 USD',
      t === zh ? '无变动 0.00 USD' : 'No change 0.00 USD',out+'−0.01 USD',incoming+'+270215977642229.73 USD'])
  }
  for (const t of [zh,en]) assert.deepEqual(metricRow(data.metrics[0],t),
    ['demo','USD','0.00','0.00%','0.00','—','0.00%','0.00',0])
  data.fills[0].currency = 'HKD'
  assert.throws(() => readState(data))
  data.fills[0].currency = 'USD'
  data.accounts[1].currency = 'USD'
  assert.throws(() => readState(data))
})

test('strategy P&L and return each use their own ledger sign, zero or null',() => {
  const base = snapshot().metrics[0]
  for (const t of [zh,en]) {
    const loss = t === zh ? '亏损' : 'Loss'
    const gain = t === zh ? '盈利' : 'Gain'
    const flat = t === zh ? '持平' : 'Flat'
    const unknown = [t === zh ? '未知' : 'Unknown','unknown',null]
    for (const [net_minor,return_bps,net,rate] of [
      [-8,0,['−0.08','loss',loss],['0.00%','flat',flat]],
      [1,0,['0.01','gain',gain],['0.00%','flat',flat]],
      [6800,68,['68.00','gain',gain],['0.68%','gain',gain]],
      [-300,-3,['−3.00','loss',loss],['−0.03%','loss',loss]],
      [0,0,['0.00','flat',flat],['0.00%','flat',flat]],
      [null,null,unknown,unknown],
      [null,0,unknown,['0.00%','flat',flat]],
      [0,null,['0.00','flat',flat],unknown],
    ]) {
      const row = metricRow({...base,net_minor,return_bps},t,(...cell) => cell)
      assert.deepEqual(row,['demo','USD',net,rate,'0.00','—','0.00%','0.00',0])
    }
  }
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
      assert.deepEqual(metricRow(state.metrics[0],t),['demo','USD','0.00','0.00%','1.00','—','0.01%','0.00',0])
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
  assert.deepEqual(metricRow(latest.metrics[0],en),['demo','USD','−1.00','−0.01%','1.00','—','0.01%','0.00',0])
  const reopened = controller(async () => JSON.parse(JSON.stringify(review)),paint)
  for (const reader of [desk,reopened]) {
    await reader.update()
    assert.equal(latest.status,'REVIEW')
    assert.equal(permitted(latest,'start'),false)
    assert.deepEqual(latest.fills,before.fills)
    assert.deepEqual(latest.orders,before.orders)
    assert.deepEqual(latest.quotes,before.quotes)
    for (const [t,unknown] of [[zh,'未知'],[en,'Unknown']]) {
      assert.deepEqual(metricRow(latest.metrics[0],t),['demo','USD',unknown,unknown,'1.00','—',unknown,'0.00',0])
      const book = accountView(latest.accounts[0],latest,t)
      assert.deepEqual(book.fields.map(([,value]) => value),['9899.00','0.00',10,0,'10.00'])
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

function hkBought() {
  const data = bought()
  const at = '2026-03-09T05:00:00.000Z'
  Object.assign(data.config,{route:'HK-S',qty:200})
  Object.assign(data.accounts[0],{shares:0,cash_minor:1000000})
  Object.assign(data.accounts[1],{shares:200,cash_minor:599900})
  data.quotes = [{route:'HK-S',at,price_minor:2000}]
  for (const row of [...data.orders,...data.fills])
    Object.assign(row,{route:'HK-S',currency:'HKD',at,price_minor:2000,qty:200})
  data.metrics[0].currency = 'HKD'
  return data
}

test('HK bad quote keeps the HK mark only, and a non-price review retains booked metrics',() => {
  const data = hkBought()
  const at = '2026-03-09T05:00:00.000Z'
  Object.assign(data,{status:'REVIEW',allowed_actions:[]})
  const [metric] = data.metrics
  assert.deepEqual(metricRow(readState(data).metrics[0],en),
    ['demo','HKD','−1.00','−0.01%','1.00','—','0.01%','0.00',0])
  data.valuation_invalid = true
  Object.assign(metric,{net_minor:null,return_bps:null,max_drawdown_bps:null})
  for (const [t,unknown] of [[en,'Unknown'],[zh,'未知']]) {
    assert.deepEqual(metricRow(readState(data).metrics[0],t),['demo','HKD',unknown,unknown,'1.00','—',unknown,'0.00',0])
    const hk = accountView(data.accounts[1],data,t)
    assert.deepEqual(hk.fields.map(([,value]) => value),['5999.00','0.00',200,0,'20.00'])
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
      assert.deepEqual(hk.fields.map(([,value]) => value),['10000.00','0.00',0,0,'—'])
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

function pausedExit(data = bought()) {
  return {...data,status:'PAUSED',exit_id:'first',allowed_actions:['start','configure','exit','stop']}
}

function partialExit() {
  const data = pausedExit()
  const at = '2026-03-09T13:30:01.000Z'
  const sale = {order_id:'two',strategy:'demo',side:'SELL',route:'US-S',currency:'USD',at,qty:4,price_minor:1018}
  data.orders.push({...sale,exit_id:'first',status:'FILLED',reason:null})
  data.fills.push({...sale,execution_id:'second-fill',fee_minor:100})
  data.quotes.push({route:'US-S',price_minor:1020,at})
  Object.assign(data.accounts[0],{cash_minor:993872,shares:6})
  Object.assign(data.metrics[0],{realized_minor:-68,fees_minor:200,net_minor:-8,return_bps:0})
  data.exit_id = 'second'
  return data
}

const sell = {action:'exit',exit_id:'first',qty:4}

function checkNotice(state,cn,english) {
  assert.equal(exitNotice(state,zh),cn)
  assert.equal(exitNotice(state,en),english)
}

function checkMissingReceipt(state) {
  assert.equal(state.outcome,'unknown')
  assert.equal(state.exitCheck,null)
  checkNotice(state,'未收到有效卖出回执','No valid sale receipt received')
}

function checkRecoveredFill(state,id = 'first') {
  assert.equal(state.exitPending,false)
  checkNotice(state,'未收到有效卖出回执 · 已核对原退出号 '+id+' · 卖出已入账',
    'No valid sale receipt received · Reconciled original exit ID '+id+' · Sale booked')
}

const ledgerFaults = [
  {
    field:'fees',problem:'FEE_MISMATCH',
    change:d => {d.metrics[0].fees_minor++},
    cn:'累计费用与已入账成交不符，当前无法减仓。请刷新核实。',
    english:'Cumulative fees do not match booked fills. Exits unavailable. Refresh and verify.',
  },
  {
    field:'cash',problem:'CASH_MISMATCH',
    change:d => {d.accounts.find(a => a.currency === d.fills[0].currency).cash_minor++},
    cn:'总现金与期初余额及已入账成交不符，当前无法减仓。请刷新核实。',
    english:'Total cash does not match the opening balance and booked fills. Exits unavailable. Refresh and verify.',
  },
]

function checkLedgerFault(state,fault) {
  assert.equal(state.data,null)
  assert.equal(confirmedInputs(state),null)
  assert.equal(state.readError,fault.field)
  assert.equal(readNotice(state.readError,zh),fault.cn)
  assert.equal(readNotice(state.readError,en),fault.english)
}

async function checkLedgerReceipt(before,command,after,fault) {
  const bad = structuredClone(after)
  fault.change(bad)
  // Adding one cent to both snapshots leaves the sale delta unchanged.
  // Each must fail independently. Submit only against the original valid book.
  const shifted = structuredClone(before)
  fault.change(shifted)
  for (const frame of [shifted,bad])
    assert.throws(() => readState(frame),{message:'unmatched '+fault.field})
  const unrelated = structuredClone(after)
  unrelated.orders.at(-1).exit_id = 'other'
  const desk = controlSequence(before,bad,unrelated,after)
  await desk.update()
  assert.equal(desk.latest.data,before)
  await desk.update(command)
  assert.deepEqual(desk.calls,['GET',command])
  checkLedgerFault(desk.latest,fault)
  checkMissingReceipt(desk.latest)
  assert.equal(desk.latest.exitPending,true)
  assert.equal(desk.latest.stopAllowed,true)
  await desk.update()
  assert.equal(desk.latest.data,unrelated)
  assert.equal(desk.latest.exitPending,true)
  checkMissingReceipt(desk.latest)
  await desk.update({...command,exit_id:after.exit_id})
  await desk.update()
  checkRecoveredFill(desk.latest)
  assert.equal(desk.latest.data,after)
  assert.equal(desk.latest.readError,null)
  assert.deepEqual(desk.calls,['GET',command,'GET','GET'])
}

async function checkClosingMetrics(partial,command,flat) {
  const usd = flat.config.route === 'US-S'
  for (const t of [zh,en]) {
    const out = t === zh ? '流出 ' : 'Outflow '
    const incoming = t === zh ? '流入 ' : 'Inflow '
    const cash = usd ? [out+'−101.00 USD',incoming+'+39.72 USD',incoming+'+58.28 USD'] :
      [out+'−4001.00 HKD',incoming+'+2029.00 HKD',incoming+'+1969.00 HKD']
    assert.deepEqual(cashTexts(partial,t),cash.slice(0,2))
    assert.deepEqual(cashTexts(flat,t),cash)
  }
  const pnl = {
    field:'pnl',cn:'清仓盈亏与已入账成交不符，当前无法减仓。请刷新核实。',
    english:'Closed position P&L does not match booked fills. Exits unavailable. Refresh and verify.',
  }
  const trades = {
    field:'trades',cn:'完整平仓次数或胜率与已入账成交不符，当前无法减仓。请刷新核实。',
    english:'Closed trade count or win rate does not match booked fills. Exits unavailable. Refresh and verify.',
  }
  const [open] = readState(partial).metrics
  assert.deepEqual([open.closed_trades,open.win_rate_bps],[0,null])
  const premature = structuredClone(partial)
  Object.assign(premature.metrics[0],{closed_trades:1,win_rate_bps:0})
  assert.throws(() => readState(premature),/unmatched trades/)
  for (const [field,from,to,fault] of [
    ['realized_minor',-300,300,pnl],['net_minor',-300,300,pnl],
    ['win_rate_bps',0,10000,trades],['closed_trades',1,2,trades],
  ]) {
    const bad = structuredClone(flat)
    assert.equal(bad.metrics[0][field],from)
    bad.metrics[0][field] = to
    const restricted = {...bad,allowed_actions:bad.allowed_actions.filter(a => a !== 'stop')}
    const desk = controlSequence(partial,bad,restricted,flat)
    await desk.update()
    assert.equal(desk.latest.data,partial)
    await desk.update(command)
    assert.deepEqual(desk.calls,['GET',command])
    checkLedgerFault(desk.latest,fault)
    checkMissingReceipt(desk.latest)
    assert.equal(desk.latest.exitPending,true)
    assert.equal(desk.latest.stopAllowed,true)
    await desk.update(command)
    await desk.update()
    checkLedgerFault(desk.latest,fault)
    assert.equal(desk.latest.exitPending,true)
    assert.equal(desk.latest.stopAllowed,false)
    await desk.update({action:'stop'})
    await desk.update()
    assert.equal(desk.latest.data,flat)
    assert.equal(desk.latest.readError,null)
    assert.equal(desk.latest.stopAllowed,true)
    checkRecoveredFill(desk.latest,command.exit_id)
    assert.deepEqual(desk.calls,['GET',command,'GET','GET'])
  }

  const unknown = structuredClone(flat)
  Object.assign(unknown,{status:'REVIEW',valuation_invalid:true,allowed_actions:[],exit_id:null})
  Object.assign(unknown.metrics[0],{net_minor:null,return_bps:null,max_drawdown_bps:null})
  const [metric] = readState(unknown).metrics
  for (const t of [zh,en]) {
    const row = metricRow(metric,t)
    assert.equal(row[2],t === zh ? '未知' : 'Unknown')
    assert.deepEqual([row[5],row[7],row[8]],['0.00%','−3.00',1])
  }
  for (const patch of [{win_rate_bps:10000},{closed_trades:2}])
    assert.throws(() => readState({...unknown,metrics:[{...metric,...patch}]}),/unmatched trades/)
  unknown.metrics[0].realized_minor = 300
  assert.throws(() => readState(unknown),/unmatched pnl/)
}

function declinedExit() {
  const denied = pausedExit()
  denied.orders.push({...denied.orders[0],order_id:'two',side:'SELL',qty:4,
    exit_id:'first',status:'REJECTED',reason:'LIMIT_EXCEEDED'})
  denied.exit_id = 'second'
  return denied
}

test('an exit requires explicit permission, a current decision and whole market lots',async () => {
  const data = pausedExit()
  for (const patch of [{allowed_actions:['stop']},{exit_id:''},{quotes:[]},{status:'RUNNING'},
    {status:'STOPPED'},{status:'COMPLETE'},{status:'REVIEW'}])
    assert.equal(permitted({...data,...patch},'exit'),false)
  data.config.route = 'HK-S'
  assert.equal(permitted(data,'exit'),false)
  const hk = readState(pausedExit(hkBought()))
  assert.equal(exitProblem(hk,99),'QUANTITY_INVALID')
  assert.equal(exitProblem(hk,300),'INSUFFICIENT_SHARES')
  assert.equal(exitProblem({...hk,metrics:data.metrics},100),'MISSING_FEES') // USD cannot stand in for HKD.
  assert.equal(exitProblem(hk,100),null)
  assert.equal(exitProblem(hk,200),null)

  const first = {...sell,qty:100}
  const sale = {order_id:'two',strategy:'demo',side:'SELL',route:'HK-S',currency:'HKD',
    at:'2026-03-09T05:00:01.000Z',qty:100,price_minor:2030}
  // Isolate the reservation guard before adding REVIEW and the outstanding order.
  const frozen = structuredClone(hk)
  frozen.accounts[1].reserved_shares = 100
  const review = structuredClone(frozen)
  Object.assign(review,{status:'REVIEW',allowed_actions:[],exit_id:null})
  review.orders.push({...sale,exit_id:first.exit_id,status:'ATTEMPTED',reason:null})
  const pending = controlSequence(frozen,review)
  for (const frame of [frozen,review]) {
    await pending.update()
    const current = pending.latest.data
    assert.equal(current,frame)
    assert.equal(permitted(current,'exit'),false)
    assert.deepEqual(current.fills,hk.fills)
    for (const t of [zh,en]) {
      assert.deepEqual(cashTexts(current,t),[t === zh ? '流出 −4001.00 HKD' : 'Outflow −4001.00 HKD'])
      assert.deepEqual(accountView(current.accounts[1],current,t).fields.slice(2,4).map(([,v]) => v),[200,100])
    }
    await pending.update(first)
  }
  assert.deepEqual(pending.calls,['GET','GET'])

  const reduced = structuredClone(hk)
  reduced.orders.push({...sale,exit_id:first.exit_id,status:'FILLED',reason:null})
  reduced.fills.push({...sale,execution_id:'second-fill',fee_minor:100})
  reduced.quotes.push({route:'HK-S',at:sale.at,price_minor:2040})
  Object.assign(reduced.accounts[1],{cash_minor:802800,shares:100})
  Object.assign(reduced.metrics[0],{realized_minor:2850,fees_minor:200,net_minor:6800,return_bps:68})
  reduced.exit_id = 'second'
  for (const fault of ledgerFaults) await checkLedgerReceipt(hk,first,reduced,fault)
  const flat = structuredClone(reduced)
  const last = {...sale,order_id:'three',at:'2026-03-09T05:00:02.000Z',price_minor:1970}
  flat.orders.push({...last,exit_id:'second',status:'FILLED',reason:null})
  flat.fills.push({...last,execution_id:'third-fill',fee_minor:100})
  flat.quotes.push({route:'HK-S',at:last.at,price_minor:1980})
  Object.assign(flat.accounts[1],{cash_minor:999700,shares:0})
  Object.assign(flat.metrics[0],{realized_minor:-300,net_minor:-300,return_bps:-3,fees_minor:300,
    win_rate_bps:0,closed_trades:1,max_drawdown_bps:71})
  flat.exit_id = 'third'
  const desk = controlSequence(hk,reduced,flat)
  await desk.update()
  await desk.update({...first,qty:integerInput('100.000000000000001')})
  assert.deepEqual(desk.calls,['GET'])
  assert.equal(desk.latest.exitUsed,false)
  assert.equal(desk.latest.exitPending,false)
  assert.ok(desk.latest.stopAllowed)
  await desk.update({...first,qty:integerInput('100')})
  assert.equal(desk.latest.outcome,'filled')
  const rest = desk.latest.data
  assert.deepEqual([rest.exit_id,rest.accounts[1].shares,rest.accounts[1].reserved_shares],['second',100,0])
  assert.equal(exitProblem(rest,100),null)
  assert.equal(exitProblem(rest,200),'INSUFFICIENT_SHARES')
  await desk.update(first)
  assert.deepEqual(desk.calls,['GET',first])
  const second = {...first,exit_id:rest.exit_id}
  await desk.update(second)
  assert.deepEqual(desk.calls,['GET',first,second])
  assert.equal(desk.latest.outcome,'filled')
  assert.equal(exitProblem(desk.latest.data,100),'NO_POSITION')
  await checkClosingMetrics(reduced,second,flat)
})

test('sell once per explicit paused decision, partial then flat, no sample then zero wins',async () => {
  const flat = partialExit()
  const at = '2026-03-09T13:30:02.000Z'
  const last = {order_id:'three',strategy:'demo',side:'SELL',route:'US-S',currency:'USD',at,qty:6,price_minor:988}
  flat.orders.push({...last,exit_id:'second',status:'FILLED',reason:null})
  flat.fills.push({...last,execution_id:'third-fill',fee_minor:100})
  flat.quotes.push({route:'US-S',price_minor:990,at})
  Object.assign(flat.accounts[0],{cash_minor:999700,shares:0})
  Object.assign(flat.metrics[0],{realized_minor:-300,net_minor:-300,return_bps:-3,fees_minor:300,
    win_rate_bps:0,closed_trades:1,max_drawdown_bps:3})
  flat.exit_id = 'third'
  const first_frame = {...flat.quotes[0],currency:'USD',model:'offline',action:'BUY',
    min_move_bps:0,reference_minor:990}
  assert.equal(readState({...flat,first_frame}).first_frame,first_frame)
  const frames = [pausedExit(),partialExit(),flat]
  let latest
  const posts = []
  const desk = controller(async command => {
    if (command) posts.push(command)
    return frames.shift()
  },state => {latest=state})
  await desk.update()
  for (const qty of [0,-1,1.5,'4',11]) await desk.update({...sell,qty})
  await desk.update({...sell,exit_id:'stale'})
  assert.deepEqual(posts,[])
  const first = desk.update(sell)
  assert.equal(latest.outcome,'pending')
  await desk.update(sell)
  await first
  await desk.update(sell)
  assert.deepEqual(posts,[sell])
  assert.equal(latest.outcome,'filled')
  assert.equal(latest.exitPending,false)
  for (const t of [zh,en]) {
    const {data} = latest
    assert.equal(exitWarning(latest.exitPending,latest.outcome,t),null)
    assert.equal(orderLabel(data.orders[1].status,t),t === zh ? '已成交' : 'Filled')
    assert.deepEqual(accountView(data.accounts[0],data,t).fields.map(([,v]) => v),['9938.72','0.00',6,0,'10.20'])
    assert.deepEqual(metricRow(data.metrics[0],t),['demo','USD','−0.08','0.00%','2.00','—','0.01%','−0.68',0])
  }
  const rest = {action:'exit',exit_id:'second',qty:6}
  await desk.update(rest)
  assert.equal(latest.outcome,'filled')
  assert.equal(exitProblem(latest.data,1),'NO_POSITION')
  await desk.update({...sell,exit_id:'third'})
  await desk.update({action:'configure',base_config:flat.config,config:{...flat.config,stop_loss_bps:501}})
  assert.deepEqual(posts,[sell,rest])
  for (const t of [zh,en]) {
    const {data} = latest
    assert.deepEqual(accountView(data.accounts[0],data,t).fields.map(([,v]) => v),['9997.00','0.00',0,0,'9.90'])
    assert.deepEqual(metricRow(data.metrics[0],t),['demo','USD','−3.00','−0.03%','3.00','0.00%','0.03%','−3.00',1])
  }
  await checkClosingMetrics(partialExit(),rest,flat)

  // Extend only the ledger copies. The first round lost 300.
  // A sale at 1020 exactly covers both fees. 1021 earns 10 despite the cumulative loss.
  for (const [wins,rate,priorRate] of [[1,312,323],[3,938,968]]) {
    const book = structuredClone(flat)
    const [metric] = book.metrics
    const [account] = book.accounts
    for (let i = 1; i < 32; i++) {
      const price = i <= wins ? 1021 : 1020
      for (const [side,price_minor] of [['BUY',1000],['SELL',price]]) {
        const order_id = side+i
        const terms = {...flat.fills[0],order_id,at,price_minor}
        const order = {...flat.orders[0],order_id,at,price_minor,side}
        book.orders.push(side === 'SELL' ? {...order,exit_id:order_id} : order)
        book.fills.push({...terms,execution_id:order_id+'-fill',...(side === 'SELL' ? {side} : {})})
      }
    }
    const net = -300 + wins * 10
    account.cash_minor = 1000000 + net
    Object.assign(metric,{closed_trades:32,win_rate_bps:rate,realized_minor:net,net_minor:net,
      fees_minor:6500,max_drawdown_bps:5})
    assert.equal(readState(book),book) // Half-even in both directions at 312.5 and 937.5 bp.
    metric.win_rate_bps = 0
    assert.throws(() => readState(book),/unmatched trades/)

    // Leave the final purchase open. Only the earlier 31 rounds count.
    book.orders.pop()
    book.fills.pop()
    account.shares = 10
    account.cash_minor -= 10100
    Object.assign(metric,{closed_trades:31,win_rate_bps:priorRate,fees_minor:6400,net_minor:net-200,return_bps:-5})
    assert.equal(readState(book),book)
    metric.win_rate_bps = rate
    assert.throws(() => readState(book),/unmatched trades/)
  }
})

test('a sale needs net cash and cumulative fees on both the response and original-ID reread',async () => {
  for (const fault of ledgerFaults) await checkLedgerReceipt(pausedExit(),sell,partialExit(),fault)
  for (const lost of [false,true]) for (const change of [
    d => {d.accounts[0].cash_minor++},
    d => {d.accounts[0].cash_minor = 989900}, // stale pre-sale cash
    d => {d.accounts[0].cash_minor = 993972}, // gross proceeds without the fee
    d => {d.metrics[0].fees_minor = 100},
    d => {d.metrics[0].fees_minor = 300},
    d => {d.metrics[0].strategy = 'other'},
    d => {d.metrics[0].currency = 'HKD'},
  ]) {
    const before = pausedExit()
    const bad = partialExit()
    change(bad)
    const frames = [before,bad]
    const calls = []
    let latest
    const desk = controller(async command => {
      calls.push(command ?? 'GET')
      if (lost && command) throw new Error('unknown') // request maps 503 to unknown
      return frames.shift()
    },state => {latest=state})
    await desk.update()
    await desk.update(sell)
    if (lost) {
      assert.equal(latest.outcome,'unknown')
      assert.equal(latest.exitPending,true)
      await desk.update()
    }
    assert.equal(latest.outcome,'unknown')
    assert.equal(latest.exitPending,true)
    assert.equal(latest.data,null)
    checkMissingReceipt(latest)
    for (const t of [zh,en]) assert.equal(exitWarning(latest.exitPending,latest.outcome,t),
      warningText(t))
    await desk.update(sell)
    await desk.update({...sell,exit_id:'second'})
    await desk.update({action:'start',config:before.config})
    assert.deepEqual(calls,lost ? ['GET',sell,'GET'] : ['GET',sell])
    frames.push(partialExit())
    await desk.update()
    assert.deepEqual(calls,lost ? ['GET',sell,'GET','GET'] : ['GET',sell,'GET'])
    assert.equal(latest.exitPending,false)
    assert.equal(latest.outcome,'unknown') // A read does not acknowledge the original POST.
    checkRecoveredFill(latest)
    const {data} = latest
    assert.deepEqual([data.accounts[0].cash_minor,data.accounts[0].shares,data.metrics[0].fees_minor],
      [993872,6,200])
    for (const t of [zh,en]) {
      assert.equal(exitWarning(latest.exitPending,latest.outcome,t),null)
      assert.equal(accountView(data.accounts[0],data,t).fields[0][1],'9938.72')
      assert.equal(metricRow(data.metrics[0],t)[4],'2.00')
    }
  }
})

test('the exit baseline copies only the selling strategy and currency',() => {
  assert.equal(exitProblem(readState(pausedExit(snapshot())),1),null) // A real zero fee.
  const data = pausedExit()
  const [buy] = data.fills
  const [metric] = data.metrics
  for (const [strategy,route,currency] of [['other','US-S','USD'],['demo','HK-S','HKD']]) {
    const order_id = strategy+'-'+route
    const entry = route === 'HK-S' ? hkBought() : bought()
    data.orders.push({...entry.orders[0],strategy,order_id})
    const account = data.accounts.find(a => a.currency === currency)
    account.shares += entry.fills[0].qty
    account.cash_minor -= currency === 'USD' ? 10050 : 400050
    data.fills.unshift({...entry.fills[0],strategy,order_id,execution_id:order_id+'-fill',fee_minor:50})
    data.metrics.unshift({...metric,strategy,currency,fees_minor:50})
    const shifted = structuredClone(data)
    shifted.metrics[0].fees_minor--
    shifted.metrics.at(-1).fees_minor++
    assert.throws(() => readState(shifted),/unmatched fees/)
  }
  const basis = exitBasis(readState(data))
  assert.equal(exitProblem(data,sell.qty),null)
  const shifted = structuredClone(data)
  shifted.accounts[1].cash_minor--
  assert.equal(exitProblem(shifted,sell.qty),'CASH_MISMATCH')
  shifted.accounts[0].cash_minor++
  assert.throws(() => readState(shifted),/unmatched cash/)
  assert.deepEqual(basis.fills,[buy])
  assert.equal(basis.fees_minor,100)
  // Close demo/USD only. Other USD shares and demo/HKD remain open.
  const sale = {strategy:'demo',route:'US-S',currency:'USD',order_id:'close',side:'SELL',
    qty:10,price_minor:1018,at:'2026-03-09T13:30:01.000Z'}
  data.orders.push({...sale,exit_id:data.exit_id,status:'FILLED',reason:null})
  data.fills.push({...sale,execution_id:'close-fill',fee_minor:50})
  data.exit_id = 'second'
  data.accounts[0].shares -= 10
  data.accounts[0].cash_minor += 10130
  Object.assign(metric,{fees_minor:150,realized_minor:30,net_minor:30,return_bps:0,closed_trades:1,win_rate_bps:10000})
  assert.equal(readState(data),data)
  for (const t of [zh,en]) {
    const out = t === zh ? '流出 ' : 'Outflow '
    assert.deepEqual(cashTexts(data,t),[out+'−4000.50 HKD',out+'−100.50 USD',out+'−101.00 USD',
      (t === zh ? '流入 ' : 'Inflow ')+'+101.30 USD'])
  }
  metric.win_rate_bps = 0
  assert.throws(() => readState(data),/unmatched trades/)
  metric.win_rate_bps = 10000
  metric.realized_minor = -150
  assert.throws(() => readState(data),/unmatched pnl/)
  buy.fee_minor = 0
  assert.equal(basis.fills[0].fee_minor,100)
})

for (const lost of [false,true]) {
  const path = lost ? 'original-ID GET after 503' : 'direct POST response'
  for (const [result,make] of [['filled',partialExit],['rejected',declinedExit]]) {
    const cases = {
      valid:null,
      erasedBuyFee:d => {d.fills[0].fee_minor = 0},
      replacedExecution:d => {d.fills[0].execution_id = 'replacement'},
      changedBuyPrice:d => {
        d.fills[0].price_minor++
        d.orders[0].price_minor++
        d.accounts[0].cash_minor -= d.fills[0].qty // Keep the receipt internally consistent.
      },
      extraZeroFeeFill:d => {
        d.orders.push({...d.orders[0],order_id:'extra'})
        d.fills.push({...d.fills[0],order_id:'extra',execution_id:'extra-fill',fee_minor:0})
      },
      changedBuyFeeAndTotal:d => {
        d.fills[0].fee_minor++
        d.metrics[0].fees_minor++
        d.accounts[0].cash_minor--
      },
      missingCent:d => {d.accounts[0].cash_minor--},
      extraFee:d => {d.metrics[0].fees_minor += 100},
      missingShare:d => {d.accounts[0].shares--},
      frozenShares:d => {d.accounts[0].reserved_shares++},
      reservedCash:d => {d.accounts[0].reserved_minor++},
    }
    if (result === 'rejected') cases.missingReason = d => {d.orders.at(-1).reason = null}
    for (const [name,change] of Object.entries(cases)) {
      test(path+' / '+result+' / '+name,async () => {
        const before = pausedExit()
        const reply = make()
        if (change) change(reply)
        readState(before)
        // Some contradictions are visible even without the pre-sale book.
        if (name === 'missingShare' || name === 'extraZeroFeeFill')
          assert.throws(() => readState(reply),/unmatched shares/)
        else if (name === 'erasedBuyFee' || name === 'extraFee')
          assert.throws(() => readState(reply),/unmatched fees/)
        else if (name === 'missingCent') assert.throws(() => readState(reply),/unmatched cash/)
        else readState(reply)
        const frames = [before,reply]
        const calls = []
        let latest
        const desk = controller(async command => {
          calls.push(command ?? 'GET')
          if (lost && command) throw new Error('unknown')
          return frames.shift()
        },state => {latest=state})
        await desk.update()
        await desk.update(sell)
        if (lost) {
          assert.equal(latest.outcome,'unknown')
          assert.equal(latest.exitPending,true)
          checkMissingReceipt(latest)
          await desk.update()
        }
        assert.equal(latest.exitPending,!!change)
        assert.equal(latest.outcome,lost || change ? 'unknown' : result)
        assert.equal(latest.reason,!lost && !change && result === 'rejected' ? 'LIMIT_EXCEEDED' : null)
        assert.deepEqual(latest.data,change ? null : reply)
        if (change) checkMissingReceipt(latest)
        else if (!lost) checkNotice(latest,null,null)
        else if (result === 'filled') checkRecoveredFill(latest)
        else checkNotice(latest,'未收到有效卖出回执 · 已核对原退出号 first · 卖出已拒绝 · 超过风控限额',
          'No valid sale receipt received · Reconciled original exit ID first · Sale rejected · Risk limit exceeded')
        for (const t of [zh,en]) {
          assert.equal(exitWarning(latest.exitPending,latest.outcome,t),change ?
            warningText(t) : null)
          if (!change) assert.equal(orderLabel(latest.data.orders.at(-1).status,t),
            result === 'filled' ? (t === zh ? '已成交' : 'Filled') : (t === zh ? '已拒绝' : 'Rejected'))
        }
        await desk.update(sell)
        if (change) {
          await desk.update({...sell,exit_id:'second'})
          await desk.update({action:'start',config:before.config})
          assert.equal(latest.exitPending,true)
        }
        assert.deepEqual(calls,lost ? ['GET',sell,'GET'] : ['GET',sell])
      })
    }
  }
}

test('declined sales show the supplied reason and never become booked',async () => {
  for (const [code,cn,english] of [
    ['NO_POSITION','当前无持仓','No shares held'],
    ['INSUFFICIENT_SHARES','卖出股数超过持仓','Quantity exceeds position'],
    ['LIMIT_EXCEEDED','超过风控限额','Risk limit exceeded'],
    ['NO_NEXT_QUOTE','没有下一帧报价','No next quote'],
  ]) {
    assert.equal(reasonLabel(code,zh),cn)
    assert.equal(reasonLabel(code,en),english)
  }
  const denied = declinedExit()
  let latest
  const desk = controller(async command => command ? denied : pausedExit(),state => {latest=state})
  await desk.update()
  const before = latest.data
  await desk.update(sell)
  assert.equal(latest.outcome,'rejected')
  assert.equal(latest.reason,'LIMIT_EXCEEDED')
  for (const key of ['accounts','metrics','quotes','fills']) assert.deepEqual(latest.data[key],before[key])
  for (const t of [zh,en])
    assert.deepEqual(cashTexts(latest.data,t),[t === zh ? '流出 −101.00 USD' : 'Outflow −101.00 USD'])
  const order = latest.data.orders.at(-1)
  assert.equal(orderLabel(order.status,zh),'已拒绝')
  assert.equal(orderLabel(order.status,en),'Rejected')
})

function stateTransport(t,respond) {
  const reads = [], writes = []
  const location = Object.getOwnPropertyDescriptor(globalThis,'location')
  globalThis.location = {origin:'http://127.0.0.1:8765'}
  t.after(() => {
    if (location) Object.defineProperty(globalThis,'location',location)
    else delete globalThis.location
  })
  t.mock.method(globalThis,'fetch',(url,options) => {
    if (url === '/api/state' && !options.method) {
      const read = new Headers(options.headers).get('X-State-Read')
      reads.push(read)
      return respond(read,reads.length)
    }
    writes.push([url,options.method,JSON.parse(options.body),options.headers])
    return new Response(null,{status:503})
  })
  t.after(() => {
    for (const read of reads) assert.match(read,/^[0-9a-f]{32}$/)
    assert.equal(new Set(reads).size,reads.length)
  })
  return {reads,writes}
}

const stateProof = (read,body) => createHash('sha256').update(read,'ascii').update(body).digest('hex')
const stateReply = (body,proof) => new Response(body,{headers:{'X-State-Proof':proof}})

test('late read cannot restore a hidden desk, replay fails, fresh identical bytes restore it',async t => {
  const body = JSON.stringify(snapshot(),null,2)
  const late = Promise.withResolvers(), replay = Promise.withResolvers()
  const {reads,writes} = stateTransport(t,(read,n) => {
    if (n === 2) return late.promise
    if (n === 3) return replay.promise
    return stateReply(body,stateProof(read,body))
  })
  let latest
  const desk = controller(request,state => {latest=state})
  await desk.update()
  const first = latest.data
  assert.ok(permitted(first,'start') && latest.stopAllowed)
  const second = desk.update()
  desk.suspend()
  const third = desk.resume()
  late.resolve(stateReply(body,stateProof(reads[1],body)))
  await second
  assert.equal(latest.busy,true)
  assert.equal(latest.data,null)
  assert.equal(latest.stopAllowed,false)
  replay.resolve(stateReply(body,stateProof(reads[0],body)))
  await third
  assert.equal(latest.busy,false)
  assert.equal(latest.data,null)
  assert.equal(latest.stopAllowed,false)
  await desk.update({action:'start',config:first.config})
  await desk.update({action:'stop'})
  await desk.update()
  assert.deepEqual(latest.data,first)
  assert.ok(permitted(latest.data,'start') && latest.stopAllowed)
  assert.equal(reads.length,4)
  assert.deepEqual(writes,[])
})

test('only bound and reconciled state can settle an unconfirmed sale',async t => {
  const data = partialExit()
  const body = JSON.stringify(data)
  const wrongCash = partialExit()
  wrongCash.accounts[0].cash_minor++
  const {reads,writes} = stateTransport(t,(read,n) => {
    const bound = text => stateReply(text,stateProof(read,text))
    if (n === 1) return bound(JSON.stringify(pausedExit()))
    if (n === 2) return new Response(body)
    if (n === 3) return stateReply(body+' ',stateProof(read,body))
    if (n === 4) return stateReply(JSON.stringify({...data,allowed_actions:['stop']}),stateProof(read,body))
    if (n === 5) return stateReply(JSON.stringify({...data,exit_id:'third'}),stateProof(read,body))
    if (n === 6) return bound(JSON.stringify(wrongCash))
    return bound(body)
  })
  let latest
  const desk = controller(request,state => {latest=state})
  await desk.update()
  await desk.update(sell)
  for (const error of ['unknown','unknown','unknown','unknown','cash']) {
    await desk.update()
    assert.equal(latest.data,null)
    assert.equal(latest.readError,error)
    assert.equal(latest.stopAllowed,error === 'cash')
    assert.equal(latest.exitPending,true)
    checkMissingReceipt(latest)
    await desk.update(sell)
  }
  await desk.update()
  checkRecoveredFill(latest)
  assert.equal(latest.data.accounts[0].shares,6)
  assert.equal(reads.length,7)
  assert.deepEqual(writes,[['/api/control','POST',sell,{'Content-Type':'application/json'}]])
})

test('missing sale receipt cannot resend, resume, or take credit for a different exit',async () => {
  const other = partialExit()
  other.orders[1].exit_id = 'unrelated'
  const frames = [pausedExit(),other,partialExit()]
  let latest
  const sent = []
  const desk = controller(async command => {
    if (command) { sent.push(command); throw new Error('offline') }
    return frames.shift()
  },state => {latest=state})
  await desk.update()
  await desk.update(sell)
  assert.equal(latest.data,null)
  await desk.update()
  assert.equal(latest.outcome,'unknown')
  assert.equal(latest.exitPending,true)
  checkMissingReceipt(latest)
  await desk.update({action:'start',config:other.config})
  await desk.update({...sell,exit_id:'second'})
  await desk.update()
  assert.equal(latest.exitPending,false)
  assert.equal(latest.outcome,'unknown')
  checkRecoveredFill(latest)
  assert.equal(latest.data.accounts[0].shares,6)
  assert.deepEqual(sent,[sell])
})

function controlSequence(...frames) {
  const calls = []
  let latest
  const desk = controller(async command => {
    calls.push(command ?? 'GET')
    const frame = frames.shift()
    if (frame instanceof Error) throw frame
    return frame
  },state => {latest=state})
  return {...desk,calls,get latest() {return latest}}
}

async function checkOpeningConflict(valid,invalid,error = /first frame/,exitQty = valid.config.qty) {
  assert.throws(() => readState(invalid),error)
  const restored = structuredClone(valid)
  const desk = controlSequence(valid,invalid,restored)
  await desk.update()
  assert.equal(desk.latest.data,valid)
  assert.equal(desk.latest.readError,null)
  await desk.update()
  assert.equal(desk.latest.data,null)
  assert.equal(desk.latest.readError,'unknown')
  assert.equal(confirmedInputs(desk.latest),null)
  for (const command of [{action:'configure',base_config:valid.config,config:valid.config},
    {action:'start',config:valid.config},{action:'pause'},
    {action:'exit',exit_id:valid.exit_id,qty:exitQty},{action:'stop'}]) {
    assert.equal(permitted(desk.latest.data,command.action),false)
    await desk.update(command)
    assert.deepEqual(desk.calls,['GET','GET'])
    assert.equal(desk.latest.data,null)
  }
  await desk.update()
  assert.equal(desk.latest.data,restored)
  assert.equal(desk.latest.readError,null)
  assert.deepEqual(desk.calls,['GET','GET','GET'])
  return desk.latest.data
}

for (const [route,make,reference] of [['US-S',bought,990],['HK-S',hkBought,1980]]) {
  for (const fault of ledgerFaults) test(route+' blocks bad '+fault.field+' without using the exit ID or retrying',async () => {
    const before = pausedExit(make())
    const bad = structuredClone(before)
    fault.change(bad)
    const command = {...sell,qty:route === 'US-S' ? 4 : 100}
    assert.equal(exitProblem(bad,command.qty),fault.problem)
    const desk = controlSequence(before,bad,structuredClone(before))
    await desk.update()
    assert.equal(desk.latest.data,before)
    await desk.update()
    checkLedgerFault(desk.latest,fault)
    assert.equal(desk.latest.exitPending,false)
    assert.equal(desk.latest.stopAllowed,true)
    await desk.update(command)
    assert.deepEqual(desk.calls,['GET','GET'])
    await desk.update()
    assert.deepEqual(desk.calls,['GET','GET','GET'])
    assert.equal(desk.latest.readError,null)
    assert.equal(desk.latest.exitPending,false)
    assert.equal(desk.latest.exitUsed,false)
    assert.equal(desk.latest.data.exit_id,command.exit_id)
    assert.equal(exitProblem(desk.latest.data,command.qty),null)
  })

  test(route+' blocks exits on a share mismatch until a valid poll',async () => {
    const valid = pausedExit(make())
    const own = valid.accounts.findIndex(a => a.currency === valid.fills[0].currency)
    const qty = route === 'US-S' ? 10 : 200
    const inflated = route === 'US-S' ? 11 : 300
    assert.equal(Object.hasOwn(valid.fills[0],'side'),false) // legacy BUY
    assert.equal(exitProblem(readState(valid),qty),null)
    for (const [index,shares] of [[own,inflated],[1-own,100]]) {
      const bad = structuredClone(valid)
      bad.accounts[index].shares = shares
      const restored = await checkOpeningConflict(valid,bad,/unmatched shares/,index === own ? inflated : qty)
      assert.equal(restored.accounts[own].shares,qty)
      assert.equal(exitProblem(restored,qty),null)
      assert.equal(exitProblem(restored,inflated),'INSUFFICIENT_SHARES')
    }
    // The total across both accounts can match even when the currency is wrong.
    const misplaced = structuredClone(valid)
    misplaced.accounts[own].shares = 0
    misplaced.accounts[1-own].shares = qty
    assert.throws(() => readState(misplaced),/unmatched shares/)
  })

  function decided() {
    const data = make()
    const first_frame = {...data.quotes[0],model:'offline',action:'BUY',currency:data.orders[0].currency,
      min_move_bps:101,reference_minor:reference}
    return {...data,first_frame,status:'PAUSED',allowed_actions:['configure','start','stop'],
      config:{...data.config,min_move_bps:101}}
  }

  test(route+' keeps seven saved fields until the legacy threshold is explicitly edited',async () => {
    const initial = decided()
    delete initial.config.min_move_bps
    initial.first_frame.min_move_bps = 0
    const base = {...initial.config}
    assert.equal(Object.keys(base).length,7)
    const start = controlSequence(initial,{...initial,status:'RUNNING',allowed_actions:['pause','stop']})
    await start.update()
    assert.equal(confirmedInputs(start.latest).inputs.min_move_bps,0)
    const conversions = ({data,draft}) => [zh,en].map(t => configConversions(data,draft,t).min_move_bps)
    const legacy = ['旧库默认值 · 0.00%','Legacy default · 0.00%']
    assert.deepEqual(conversions(start.latest),legacy)
    assert.equal(start.latest.draft,null)
    assert.deepEqual(start.calls,['GET'])
    await start.update({action:'start',config:start.latest.data.config})
    assert.deepEqual(start.calls,['GET',{action:'start',config:base}])
    assert.equal(start.latest.outcome,'confirmed')

    const config = {...base,min_move_bps:102}
    const save = {action:'configure',base_config:base,config}
    const zero = {...base,min_move_bps:0}
    for (const receipt of [base,zero,config]) {
      const desk = controlSequence(initial,{...initial,config:receipt})
      await desk.update()
      desk.edit(initial.config,'min_move_bps',integerInput('1e-400'))
      assert.deepEqual(conversions(desk.latest),[null,null])
      await desk.update(desk.latest.draft)
      assert.deepEqual(desk.calls,['GET'])
      desk.edit(initial.config,'min_move_bps',integerInput('102'))
      assert.deepEqual(conversions(desk.latest),['草稿 · 1.02%','Draft · 1.02%'])
      assert.deepEqual(desk.latest.draft,save)
      desk.edit(initial.config,null)
      assert.deepEqual(conversions(desk.latest),legacy)
      assert.equal(desk.latest.draft,null)
      assert.deepEqual(desk.latest.data.config,base)
      assert.deepEqual(desk.calls,['GET'])
      desk.edit(initial.config,'min_move_bps',102)
      await desk.update(desk.latest.draft)
      assert.deepEqual(desk.calls,['GET',save])
      assert.equal(desk.latest.outcome,receipt === config ? 'confirmed' : 'unknown')
      if (receipt === config) assert.deepEqual(conversions(desk.latest),['已保存 · 1.02%','Saved · 1.02%'])
      assert.equal(desk.latest.data.first_frame.min_move_bps,0)
    }

    // An explicit zero from another editor changes the baseline even though both display 0.
    const stale = controlSequence(initial,{...initial,config:zero})
    await stale.update()
    stale.edit(initial.config,'min_move_bps',0)
    assert.deepEqual(conversions(stale.latest),['草稿 · 0.00%','Draft · 0.00%'])
    stale.edit(initial.config,'min_move_bps',102)
    const old = stale.latest.draft
    await stale.update()
    checkDraftLost(stale.latest)
    assert.deepEqual(conversions(stale.latest),['已保存 · 0.00%','Saved · 0.00%'])
    await stale.update(old)
    assert.equal(stale.latest.outcome,'conflict')
    assert.deepEqual(stale.calls,['GET','GET'])
  })

  test(route+' saves just the model, preserving the actual first decision on reopen',async () => {
    const initial = decided()
    const changed = structuredClone(initial)
    changed.config.model = 'hold_only'
    const configure = {action:'configure',base_config:initial.config,config:changed.config}
    const desk = controlSequence(initial,changed)
    await desk.update()
    for (const model of [null,'','OFFLINE','other',false,0,['offline'],{}]) {
      const config = {...initial.config,model}
      assert.throws(() => readState({...initial,config}),/state/)
      await desk.update({...configure,config})
    }
    const missing = {...initial.config}
    delete missing.model
    // Only the store reader can normalize legacy rows. Wire data must be explicit.
    assert.throws(() => readState({...initial,config:missing}),/state/)
    await desk.update({...configure,config:missing})
    assert.deepEqual(desk.calls,['GET'])
    assert.equal(confirmed(initial,configure),false)
    await desk.update(configure)
    assert.equal(desk.latest.outcome,'confirmed')
    assert.deepEqual(desk.latest.data.first_frame,initial.first_frame)
    assert.deepEqual(desk.calls,['GET',configure])
    const fresh = controlSequence({...changed,logs:[...changed.logs,{code:'RECONCILED',at:initial.first_frame.at}]})
    await fresh.update()
    assert.equal(fresh.latest.data.config.model,'hold_only')
    assert.deepEqual(fresh.latest.data.first_frame,initial.first_frame)
    assert.deepEqual(fresh.calls,['GET'])
    await checkOpeningConflict(changed,{...changed,first_frame:{...initial.first_frame,model:'hold_only'}})
    await checkOpeningConflict(changed,{...changed,config:{...changed.config,model:null}},/state/)

    const held = unbooked()
    held.orders = []
    Object.assign(held.first_frame,{model:'hold_only',action:'HOLD'})
    assert.equal(readState(held).first_frame.model,'hold_only')
    assert.equal(held.config.model,'offline')
    assert.equal(readState({...changed,first_frame:null}).first_frame,null)
  })

  test(route+' keeps the opening evidence across reconfiguration, later HOLD and reopen',async () => {
    const initial = decided()
    const changed = structuredClone(initial)
    changed.config.min_move_bps = 102
    const reopened = structuredClone(changed)
    const at = initial.first_frame.at.replace(':00.000Z',':01.000Z')
    reopened.quotes.push({route,at,price_minor:route === 'US-S' ? 1020 : 2040})
    reopened.logs.push({code:'HOLD',at},{code:'RECONCILED',at})
    const reader = controlSequence(initial,changed)
    const configure = {action:'configure',base_config:initial.config,config:changed.config}
    await reader.update()
    await reader.update(configure)
    assert.equal(reader.latest.outcome,'confirmed')
    assert.deepEqual(reader.latest.data.first_frame,initial.first_frame)
    assert.deepEqual(reader.calls,['GET',configure])
    const fresh = controlSequence(reopened)
    await fresh.update()
    assert.deepEqual(fresh.latest.data.first_frame,initial.first_frame)
    assert.equal(fresh.latest.data.config.min_move_bps,102)
    assert.deepEqual(fresh.calls,['GET'])
  })

  function unbooked() {
    const data = decided()
    data.fills = []
    data.metrics = []
    for (const a of data.accounts) Object.assign(a,{shares:0,cash_minor:1000000})
    return data
  }

  test(route+' separates HOLD, risk rejection and pending BUY without a mark',() => {
    const data = unbooked()
    function checkNoFlow() {
      const state = readState(data)
      for (const t of [zh,en]) assert.deepEqual(fillRows(state,t),[])
      assert.deepEqual(state.accounts.map(a => a.cash_minor),[1000000,1000000])
    }
    const order = data.orders.pop()
    data.first_frame.action = 'HOLD'
    for (const threshold of [102,0]) {
      // Even when the tape would suggest BUY, the captured action wins.
      data.first_frame.min_move_bps = threshold
      assert.equal(readState(data).first_frame.action,'HOLD')
    }
    data.orders.push({...order,status:'REJECTED',reason:'LIMIT_EXCEEDED'})
    assert.throws(() => readState(data),/first frame/)
    data.first_frame.action = 'BUY'
    assert.equal(readState(data).first_frame.min_move_bps,0)
    checkNoFlow()
    assert.throws(() => readState({...data,orders:[]}),/first frame/)
    assert.throws(() => readState({...data,orders:[{...data.orders[0],price_minor:order.price_minor+1}]}),/first frame/)
    data.quotes = []
    assert.throws(() => readState(data),/first frame/)
    Object.assign(data,{status:'REVIEW',allowed_actions:[]})
    data.accounts.find(a => a.currency === order.currency).reserved_minor = order.qty*order.price_minor
    for (const status of ['READY','ATTEMPTED','CONFIRMED']) {
      data.orders = [{...order,status}]
      assert.equal(readState(data).orders[0].status,status)
      checkNoFlow()
      for (const t of [zh,en]) assert.notEqual(orderLabel(status,t),t('filled'))
    }
  })

  for (const status of ['READY','ATTEMPTED','CONFIRMED']) {
    test(route+' '+status+' requires the exact opening reserve in its own currency',async () => {
      const data = unbooked()
      Object.assign(data,{status:'REVIEW',allowed_actions:[],quotes:[]})
      const order = data.orders[0]
      order.status = status
      const own = data.accounts.findIndex(a => a.currency === order.currency)
      const amount = route === 'US-S' ? 10000 : 400000
      data.accounts[own].reserved_minor = amount
      const doubleDeduction = structuredClone(data)
      doubleDeduction.accounts[own].cash_minor -= amount
      assert.throws(() => readState(doubleDeduction),/unmatched cash/)
      for (const [index,value] of [[own,0],[own,amount-1],[own,amount+100],[1-own,1]]) {
        const bad = structuredClone(data)
        bad.accounts[index].reserved_minor = value
        await checkOpeningConflict(data,bad)
      }
    })
  }

  test(route+' rejects a booked sale after a rejected opening but permits NO_POSITION',async () => {
    const data = unbooked()
    const buy = data.orders[0]
    data.config.max_order_minor = buy.qty * buy.price_minor - 1
    Object.assign(buy,{status:'REJECTED',reason:'LIMIT_EXCEEDED'})
    data.exit_id = 'second'
    data.allowed_actions.push('exit')
    const bad = structuredClone(data)
    const sale = partialExit()
    const qty = route === 'US-S' ? 4 : 100
    const terms = {route,currency:buy.currency,qty,at:buy.at.replace(':00.000Z',':01.000Z'),
      price_minor:route === 'US-S' ? 1018 : 2030}
    bad.orders.push({...sale.orders[1],...terms})
    bad.fills.push({...sale.fills[1],...terms})
    await checkOpeningConflict(data,bad)

    const denied = structuredClone(data)
    denied.orders.push({...buy,order_id:'two',side:'SELL',qty,exit_id:'first',reason:'NO_POSITION'})
    assert.equal(readState(denied),denied)

    const single = structuredClone(denied)
    single.orders[1].qty = 1
    if (route === 'HK-S') {
      assert.equal(denied.orders[1].qty,100)
      await checkOpeningConflict(denied,single,/invalid rejected sale quantity/)
    } else {
      assert.equal(readState(single),single)
    }

    const largest = structuredClone(denied)
    largest.orders[1].qty = route === 'HK-S' ? 999_999_900 : 999_999_999
    assert.equal(readState(largest),largest)
    const oversized = structuredClone(denied)
    oversized.orders[1].qty = 1_000_000_000
    await checkOpeningConflict(denied,oversized,/invalid rejected sale quantity/)
  })

  test(route+' checks the model input tick without inferring a new signal',async () => {
    const data = decided()
    const previous = structuredClone(data)
    previous.first_frame.reference_minor++
    // Isolate the price tick on HOLD, with the mark still matching the model input.
    const hold = unbooked()
    hold.orders = []
    hold.first_frame.action = 'HOLD'
    hold.first_frame.min_move_bps = hold.config.min_move_bps = 200
    const current = structuredClone(hold)
    current.first_frame.price_minor++
    current.quotes[0].price_minor++
    if (route === 'HK-S') {
      await checkOpeningConflict(data,previous)
      await checkOpeningConflict(hold,current)
      // Each input can land on a five-cent tick that is not a ten-cent tick.
      const priorTick = structuredClone(hold)
      priorTick.first_frame.reference_minor = 1985
      assert.equal(readState(priorTick),priorTick)
      const openingTick = structuredClone(hold)
      openingTick.first_frame.price_minor = 2005
      openingTick.quotes[0].price_minor = 2005
      assert.equal(readState(openingTick),openingTick)
    } else {
      assert.equal(readState(previous),previous)
      assert.equal(readState(current),current)
    }
  })

  test(route+' never reconstructs missing evidence and clears a conflicting snapshot',async () => {
    const data = decided()
    const old = structuredClone(data)
    delete old.first_frame
    const reader = controlSequence(data,old,{...data,first_frame:null})
    for (const expected of [data.first_frame,undefined,null]) {
      await reader.update()
      assert.deepEqual(reader.latest.data.first_frame,expected)
    }
    const frame = data.first_frame
    for (const change of [
      {currency:route === 'US-S' ? 'HKD' : 'USD'},{action:'HOLD'},{action:'SELL'},{model:'other'},
      {at:frame.at.replace('.000Z','.001Z')},{price_minor:frame.price_minor+1},
      {reference_minor:0},{reference_minor:0.5},{min_move_bps:null},{min_move_bps:10001},
    ]) {
      const invalid = {...data,first_frame:{...frame,...change}}
      await checkOpeningConflict(data,invalid)
    }
  })
}

// Match test_opening_quote_age's two clocks. These frames exercise the page controller only.
for (const [route,make,minute] of [
  ['US-S',bought,'2026-03-09T13:30:'],
  ['HK-S',hkBought,'2026-03-09T05:00:'],
]) {
  const quote = minute+'00.000Z'
  const decision = minute+'04.999Z'
  const expired = minute+'05.000Z'
  function delayedBuy() {
    const data = make()
    data.orders[0].decision_at = decision
    data.fills[0].at = decision
    return data
  }

  test(route+' preserves the 4999 ms opening on GET, recovery and the resume receipt',async () => {
    const running = delayedBuy()
    const reopened = {...structuredClone(running),status:'PAUSED',exit_id:'first',
      allowed_actions:['configure','start','stop','exit'],logs:[{code:'RECONCILED',at:minute+'06.000Z'}]}
    const resumed = {...structuredClone(running),logs:[...reopened.logs,{code:'START',at:minute+'07.000Z'}]}
    const desk = controlSequence(running)
    const fresh = controlSequence(reopened,resumed)
    const start = {action:'start',config:reopened.config}
    for (const [reader,command,frame] of [[desk,undefined,running],[fresh,undefined,reopened],[fresh,start,resumed]]) {
      await reader.update(command)
      const {data,outcome,readError} = reader.latest
      assert.equal(readError,null)
      assert.equal(outcome,command ? 'confirmed' : null)
      assert.equal(data,frame)
      assert.deepEqual([data.orders[0].route,data.quotes[0].at,data.orders[0].at,
        data.orders[0].decision_at,data.fills[0].at],[route,quote,quote,decision,decision])
      const account = data.accounts.find(a => a.currency === data.orders[0].currency)
      assert.equal(accountView(account,data,zh).asOf,quote)
      assert.equal(configLimits(data).stopCap,500)
    }
    assert.deepEqual(desk.calls,['GET'])
    assert.deepEqual(fresh.calls,['GET',start])
  })

  test(route+' keeps a 5000 ms QUOTE_STALE rejection without a fill',async () => {
    const data = make()
    Object.assign(data,{status:'REVIEW',allowed_actions:[],fills:[],metrics:[]})
    for (const account of data.accounts) Object.assign(account,{shares:0,cash_minor:1000000})
    // The rejection exposes the original quote, not the internal decision clock.
    Object.assign(data.orders[0],{status:'REJECTED',reason:'QUOTE_STALE'})
    for (const frame of [data,structuredClone(data)]) {
      const reader = controlSequence(frame)
      await reader.update()
      const state = reader.latest.data
      assert.deepEqual([state.orders[0].status,state.orders[0].reason],['REJECTED','QUOTE_STALE'])
      assert.deepEqual(state.fills,[])
      assert.equal(state.orders[0].at,quote)
      assert.equal(Object.hasOwn(state.orders[0],'decision_at'),false)
      assert.equal(reasonLabel(state.orders[0].reason,zh),'行情已过期')
      assert.equal(reasonLabel(state.orders[0].reason,en),'Quote expired')
      assert.equal(permitted(state,'start'),false)
      await reader.update({action:'start',config:state.config})
      assert.deepEqual(reader.calls,['GET'])
    }
    data.fills.push(make().fills[0])
    assert.throws(() => readState(data),/unmatched fill/)
  })

  test(route+' requires exact decision evidence and a single BUY execution',() => {
    const legacy = make()
    assert.equal(readState(legacy),legacy)
    legacy.orders[0].decision_at = quote
    assert.equal(readState(legacy),legacy)
    for (const change of [
      d => {delete d.orders[0].decision_at},
      d => {d.orders[0].decision_at = minute+'04.998Z'},
      d => {d.orders[0].at = decision},
      d => {d.fills[0].at = quote},
      d => {d.fills[0].at = minute+'04.998Z'},
      d => {d.orders[0].decision_at = d.fills[0].at = new Date(Date.parse(quote)-1).toISOString()},
      d => {d.orders[0].decision_at = d.fills[0].at = expired},
      d => {d.fills.pop()},
      d => {d.fills.push({...d.fills[0],execution_id:'another'})},
    ]) {
      const bad = delayedBuy()
      change(bad)
      assert.throws(() => readState(bad),/unmatched/)
    }
    for (const invalid of [null,'',decision]) {
      legacy.orders[0].decision_at = invalid
      assert.throws(() => readState(legacy),/unmatched fill/)
    }
  })
}

test('a decision timestamp cannot override the SELL execution quote',() => {
  const data = partialExit()
  assert.equal(readState(data),data)
  data.orders[1].decision_at = data.fills[1].at = '2026-03-09T13:30:01.001Z'
  assert.throws(() => readState(data),/unmatched fill/)
})

test('only accepted stock settings supply backtest inputs, including explicit zero and legacy zero',async () => {
  const initial = snapshot()
  const base = {...initial,orders:[],fills:[],metrics:[],quotes:[],allowed_actions:['configure','start','stop'],
    accounts:initial.accounts.map(a => ({...a,shares:0,cash_minor:1000000}))}
  const hk = {...base.config,route:'HK-S',qty:200,max_shares:300,min_move_bps:83}
  const desk = controlSequence(base,{...base,config:{...base.config,min_move_bps:0}},
    {...base,config:hk},{...base,config:{...hk,qty:99}},{...base,config:{...hk,min_move_bps:null}},
    {...base,allow_options:true},{...base,allowed_actions:null})
  await desk.update()
  assert.deepEqual(confirmedInputs(desk.latest),{route:'US-S',legacy:true,inputs:{qty:1,min_move_bps:0}})
  await desk.update()
  assert.deepEqual(confirmedInputs(desk.latest),{route:'US-S',legacy:false,inputs:{qty:1,min_move_bps:0}})
  await desk.update()
  assert.deepEqual(confirmedInputs(desk.latest),{route:'HK-S',legacy:false,inputs:{qty:200,min_move_bps:83}})
  for (let i=0;i<4;i++) {
    await desk.update()
    assert.equal(desk.latest.data,null)
    assert.equal(confirmedInputs(desk.latest),null)
  }
  assert.deepEqual(desk.calls,Array(7).fill('GET'))
})

test('a recovered sale stays on its original ID and cannot settle a later sale',async () => {
  const desk = controlSequence(pausedExit(),new Error('unknown'),partialExit(),partialExit(),
    new Error('unknown'),partialExit())
  await desk.update()
  await desk.update(sell)
  for (let i=0;i<2;i++) {
    await desk.update()
    assert.equal(desk.latest.outcome,'unknown')
    assert.equal(desk.latest.data.exit_id,'second')
    checkRecoveredFill(desk.latest)
  }
  const second = {...sell,exit_id:'second'}
  const posting = desk.update(second)
  assert.equal(desk.latest.outcome,'pending')
  checkNotice(desk.latest,null,null)
  await posting
  await desk.update()
  const {latest} = desk
  checkMissingReceipt(latest)
  assert.equal(latest.exitUsed,true)
  assert.equal(latest.exitPending,true)
  for (const t of [zh,en]) assert.equal(exitWarning(latest.exitPending,latest.outcome,t),warningText(t))
  await desk.update(second)
  assert.deepEqual(desk.calls,['GET',sell,'GET','GET',second,'GET'])
})

test('a denied sale stays blocked on resume only for the submitted exit ID',async () => {
  const same = pausedExit()
  const restricted = {...same,allowed_actions:['exit']}
  const next = {...same,exit_id:'second'}
  await assert.rejects(readResponse(sell,{status:403}),/denied/)
  const desk = controlSequence(pausedExit(),new Error('denied'),restricted,same,next)
  await desk.update()
  checkNotice(desk.latest,null,null)
  await desk.update(sell)
  assert.equal(desk.latest.outcome,'denied')
  assert.equal(desk.latest.exitPending,false)
  desk.suspend()
  assert.equal(desk.latest.data,null)
  assert.equal(desk.latest.outcome,null)
  checkNotice(desk.latest,null,null)

  async function checkBlocked(frame,stopAllowed) {
    assert.equal(desk.latest.data,frame)
    assert.equal(exitProblem(frame,sell.qty),null)
    assert.equal(desk.latest.draft,null)
    assert.equal(desk.latest.outcome,null)
    assert.equal(desk.latest.exitUsed,true)
    assert.equal(desk.latest.exitPending,false)
    assert.equal(desk.latest.stopAllowed,stopAllowed)
    checkNotice(desk.latest,'当前退出号已提交，请核对订单与成交，勿重发。',
      'This exit ID was already submitted. Check orders and fills. Do not resubmit.')
    await desk.update(sell)
  }
  await desk.resume()
  await checkBlocked(restricted,false)
  assert.deepEqual(desk.calls,['GET',sell,'GET'])

  await desk.update()
  await checkBlocked(same,true)
  assert.deepEqual(desk.calls,['GET',sell,'GET','GET'])

  await desk.update()
  assert.equal(desk.latest.data,next)
  assert.equal(exitProblem(next,sell.qty),null)
  assert.equal(desk.latest.draft,null)
  assert.equal(desk.latest.outcome,null)
  assert.equal(desk.latest.exitUsed,false)
  assert.equal(desk.latest.exitPending,false)
  assert.equal(desk.latest.stopAllowed,true)
  checkNotice(desk.latest,null,null)
  assert.deepEqual(desk.calls,['GET',sell,'GET','GET','GET'])
})

test('a denied GET cannot reject a lost sale and changing either ID clears the notice',async () => {
  for (const change of [d => {d.exit_id = 'third'},d => {d.orders[1].exit_id = 'unrelated'}]) {
    const changed = partialExit()
    change(changed)
    const desk = controlSequence(pausedExit(),new Error('unknown'),new Error('denied'),partialExit(),changed)
    await desk.update()
    await desk.update(sell)
    await desk.update()
    assert.equal(desk.latest.data,null)
    assert.equal(desk.latest.exitPending,true)
    checkMissingReceipt(desk.latest)
    await desk.update(sell)
    await desk.update()
    checkRecoveredFill(desk.latest)
    await desk.update()
    assert.equal(desk.latest.data,changed)
    assert.equal(desk.latest.exitCheck,null)
    checkNotice(desk.latest,null,null)
    assert.deepEqual(desk.calls,['GET',sell,'GET','GET','GET'])
  }
})

function stopFrames(manual) {
  const before = partialExit()
  before.quotes.push({route:'US-S',at:'2026-03-09T13:30:02.000Z',price_minor:990})
  Object.assign(before.metrics[0],{net_minor:-188,return_bps:-2,max_drawdown_bps:2})
  const terminal = {...structuredClone(before),status:'STOPPED',stop_reason:manual ? 'STOP' : 'STOP_LOSS',
    allowed_actions:[],exit_id:null}
  if (!manual) {
    terminal.quotes.push({route:'US-S',at:'2026-03-09T13:30:03.000Z',price_minor:950})
    Object.assign(terminal.metrics[0],{net_minor:-428,return_bps:-4,max_drawdown_bps:4})
  }
  return {before,terminal}
}

for (const lost of [false,true]) {
  const path = lost ? 'GET after 503' : 'direct response'
  for (const [name,change] of Object.entries({
    revaluationOnly:null,
    missingCent:d => {d.accounts[0].cash_minor--},
    wrongStrategy:d => {d.config.strategy = 'other'},
    wrongMetricStrategy:d => {d.metrics[0].strategy = 'other'},
    changedExecution:d => {d.fills[1].execution_id = 'replacement'},
    changedFees:d => {d.metrics[0].fees_minor++},
    changedPosition:d => {d.accounts[0].shares--},
  })) {
    test('STOP_LOSS without a matching exit / '+path+' / '+name,async () => {
      const {before,terminal} = stopFrames(false)
      const rest = {action:'exit',qty:6,exit_id:before.exit_id}
      if (change) change(terminal)
      assert.equal(terminal.orders.some(o => o.exit_id === rest.exit_id),false)
      const calls = []
      const frames = [before,terminal]
      let latest
      const desk = controller(async command => {
        calls.push(command ?? 'GET')
        if (command && lost) throw new Error('unknown')
        return frames.shift()
      },state => {latest=state})
      await desk.update()
      await desk.update(rest)
      if (lost) {
        assert.equal(latest.exitPending,true)
        assert.equal(latest.outcome,'unknown')
        await desk.update()
      }
      assert.equal(latest.exitPending,!!change)
      assert.equal(latest.outcome,change || lost ? 'unknown' : 'halted')
      if (change) checkMissingReceipt(latest)
      else if (!lost) checkNotice(latest,null,null)
      else checkNotice(latest,'未收到有效卖出回执 · 已核对原退出号 second · 已止损停机',
        'No valid sale receipt received · Reconciled original exit ID second · Stop-loss halt')
      for (const t of [zh,en]) assert.equal(exitWarning(latest.exitPending,latest.outcome,t),change ?
        warningText(t) : null)
      if (change) {
        assert.equal(latest.data,null)
      } else {
        const {data} = latest
        assert.equal(data.stop_reason,'STOP_LOSS')
        for (const key of ['accounts','orders','fills']) assert.deepEqual(data[key],before[key])
        const [m] = data.metrics
        assert.deepEqual([m.strategy,m.currency,m.fees_minor,m.net_minor,m.return_bps,m.max_drawdown_bps],
          ['demo','USD',200,-428,-4,4])
        assert.equal(accountView(data.accounts[0],data,en).asOf,'2026-03-09T13:30:03.000Z')
      }
      await desk.update(rest)
      await desk.update({...rest,exit_id:'third'})
      await desk.update({action:'start',config:before.config})
      assert.equal(latest.exitPending,!!change)
      assert.deepEqual(calls,lost ? ['GET',rest,'GET'] : ['GET',rest])
    })
  }
}

function checkUnknownStop(state) {
  assert.equal(state.action,'stop')
  assert.equal(state.outcome,'unknown')
  assert.equal(controlNotice(state,zh),'原急停请求 · 回执未知')
  assert.equal(controlNotice(state,en),'Original emergency stop request · Outcome unknown')
}

test('recovering a lost sale cannot acknowledge or overwrite an emergency stop',async () => {
  const stop = {action:'stop'}
  for (const [errors,expectedCalls] of [
    [[],['GET',sell,'GET',stop]],
    [['unknown'],['GET',sell,'GET',stop,'GET']],
    [['unknown','denied'],['GET',sell,'GET',stop,'GET','GET']],
  ]) {
    const lostStop = errors.length > 0
    const {terminal} = stopFrames(true)
    const desk = controlSequence(pausedExit(),new Error('unknown'),pausedExit(),
      ...errors.map(code => new Error(code)),terminal)
    await desk.update()
    await desk.update(sell)
    await desk.update()
    desk.edit(desk.latest.data.config,'qty',11)
    assert.equal(desk.latest.draft,null)
    checkMissingReceipt(desk.latest)
    assert.equal(desk.latest.exitPending,true)
    await desk.update(stop)
    if (lostStop) {
      checkUnknownStop(desk.latest)
      assert.equal(desk.latest.exitPending,true)
      checkNotice(desk.latest,null,null)
      if (errors[1] === 'denied') {
        await desk.update() // request maps GET 403 to Error('denied')
        desk.edit(pausedExit().config,'qty',11)
        const denied = desk.latest
        assert.deepEqual(desk.calls,['GET',sell,'GET',stop,'GET'])
        assert.equal(denied.data,null)
        assert.equal(denied.busy,false)
        assert.equal(denied.exitPending,true)
        assert.equal(denied.exitCheck,null)
        checkReadNotice(denied,'denied')
        checkUnknownStop(denied)
        checkNotice(denied,null,null)
        for (const t of [zh,en])
          assert.equal(exitWarning(denied.exitPending,denied.outcome,t),warningText(t))
        await desk.update(sell)
        await desk.update(stop)
        assert.deepEqual(desk.calls,['GET',sell,'GET',stop,'GET'])
      }
      await desk.update()
    }
    const {latest} = desk
    assert.equal(latest.action,'stop')
    assert.equal(latest.outcome,lostStop ? 'unknown' : 'confirmed')
    assert.equal(latest.reason,null)
    assert.equal(latest.data,terminal)
    checkReadNotice(latest,null)
    if (lostStop) checkUnknownStop(latest)
    else {
      assert.equal(controlNotice(latest,zh),'紧急停止 · 已确认')
      assert.equal(controlNotice(latest,en),'Emergency stop · Confirmed')
    }
    checkRecoveredFill(latest)
    for (const t of [zh,en]) assert.equal(exitWarning(latest.exitPending,latest.outcome,t),null)
    await desk.update(sell)
    await desk.update(stop)
    assert.deepEqual(desk.calls,expectedCalls)
  }
})

for (const fault of ledgerFaults) test(fault.field+' mismatch retains only the current emergency permission',async () => {
  const bad = pausedExit()
  fault.change(bad)
  const stop = {action:'stop'}
  const desk = controlSequence(bad,{...bad,allowed_actions:['exit']},bad,stopped('STOP'))
  await desk.update()
  assert.equal(desk.latest.stopAllowed,true)
  await desk.update()
  checkLedgerFault(desk.latest,fault)
  assert.equal(desk.latest.stopAllowed,false)
  await desk.update(stop)
  assert.deepEqual(desk.calls,['GET','GET'])
  await desk.update()
  await desk.update({action:'start',config:bad.config})
  await desk.update(stop)
  assert.deepEqual(desk.calls,['GET','GET','GET',stop])
  assert.equal(desk.latest.outcome,'confirmed')
  assert.equal(desk.latest.stopAllowed,false)
  assert.equal(desk.latest.readError,null)
})

test('a direct stop rejection still belongs to the stop POST',async () => {
  const stop = {action:'stop'}
  const desk = controlSequence(pausedExit(),new Error('denied'))
  await desk.update()
  await desk.update(stop)
  assert.equal(desk.latest.action,'stop')
  assert.equal(desk.latest.outcome,'denied')
  assert.equal(controlNotice(desk.latest,zh),'紧急停止 · 请求失败 · 已拒绝')
  assert.equal(controlNotice(desk.latest,en),'Emergency stop · Request failed · rejected')
  assert.deepEqual(desk.calls,['GET',stop])
})

test('manual stop and stop-loss priority leave the unsold balance intact',async () => {
  for (const manual of [true,false]) {
    const {before,terminal} = stopFrames(manual)
    const sent = []
    let latest
    const desk = controller(async command => {
      if (!command) return before
      sent.push(command)
      return terminal
    },state => {latest=state})
    await desk.update()
    const rest = {action:'exit',qty:6,exit_id:'second'}
    await desk.update(manual ? {action:'stop'} : rest)
    await desk.update(rest)
    assert.deepEqual(sent,[manual ? {action:'stop'} : rest])
    assert.equal(latest.outcome,manual ? 'confirmed' : 'halted')
    assert.equal(latest.exitPending,false)
    assert.equal(latest.data.accounts[0].shares,6)
    assert.deepEqual(latest.data.fills,before.fills)
    assert.deepEqual(latest.data.orders,before.orders)
    assert.equal(accountView(latest.data.accounts[0],latest.data,en).asOf,terminal.quotes.at(-1).at)
    assert.equal(permitted(latest.data,'exit'),false)
  }
})

test('review keeps reserved stock inside the position, bad fills and closed samples fail closed',() => {
  const review = pausedExit()
  Object.assign(review,{status:'REVIEW',allowed_actions:[],exit_id:null})
  review.orders.push({...partialExit().orders[1],status:'ATTEMPTED'})
  review.accounts[0].reserved_shares = 4
  assert.equal(permitted(readState(review),'exit'),false)
  for (const t of [zh,en])
    assert.deepEqual(accountView(review.accounts[0],review,t).fields.slice(2,4).map(([,v]) => v),[10,4])
  for (const change of [
    d => {d.accounts[0].reserved_shares = 7}, d => {delete d.metrics[0].realized_minor},
    d => {d.metrics[0].win_rate_bps = 0}, d => {d.metrics[0].closed_trades = 1},
    d => {delete d.fills[1].side}, d => {d.fills.pop()}, d => {d.fills[1].qty = 3},
    d => {d.fills.push({...d.fills[1],execution_id:'extra'})},
  ]) {
    const data = partialExit()
    change(data)
    assert.throws(() => readState(data))
  }
})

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
  await desk.update({action:'configure',base_config:latest.data.config,config:paused.config})
  assert.equal(latest.outcome,'confirmed')
  await desk.update({action:'start',config:paused.config})
  assert.equal(latest.outcome,'halted')
  assert.equal(stoppedLabel(latest.data,zh),'已止损停机')
  await desk.update()
  const book = accountView(latest.data.accounts[0],latest.data,en)
  assert.equal(book.asOf,at)
  assert.equal(book.fields[4][1],'9.40')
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
    assert.equal(latest.readError,'unknown')
    assert.equal(latest.action,null)
    assert.equal(latest.outcome,null)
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
    for (const t of [zh,en]) assert.equal(runStatus(latest,t).warning,t('verifyAfterAction'))
    for (const action of ['start','configure','pause','stop']) {
      assert.equal(permitted(latest.data,action),false)
      const config = latest.data.config
      await desk.update(action === 'configure' ? {action,base_config:config,config} : {action,config})
    }
    assert.deepEqual(sent,['stop'])
    assert.deepEqual(requests,command ? ['GET','POST stop'] : ['GET','POST stop','GET'])
    assert.deepEqual(latest.data.logs,command ? [] : [{code:'RECONCILED',at:'2026-03-09T14:01:00.000Z'}])
  }
})

function beforeStart(model) {
  const data = snapshot()
  return {...data,orders:[],fills:[],metrics:[],quotes:[],allowed_actions:['configure','start','stop'],
    accounts:data.accounts.map(a => ({...a,shares:0,cash_minor:1000000})),
    config:{...data.config,model,min_move_bps:0}}
}

for (const polled of [true,false]) {
  test('a tightened share cap retires the old edit '+(polled ? 'on GET' : 'on POST conflict'),async () => {
    const original = beforeStart('offline')
    Object.assign(original.config,{qty:10,max_shares:200,max_order_minor:500000})
    const saved = {...original,config:{...original.config,max_shares:10}}
    const fresh = {...saved,config:{...saved.config,qty:9}}
    const calls = []
    const frames = [original,structuredClone(original),...(polled ? [saved] : []),saved,fresh]
    let latest
    const desk = controller(async command => {
      calls.push(command ?? 'GET')
      if (command?.base_config?.max_shares === 200)
        return readResponse(command,{status:409,json:async () => ({error:'CONFIG_CHANGED'})})
      return frames.shift()
    },state => {latest=state})
    await desk.update()
    desk.edit(latest.data.config,'qty',11)
    const old = latest.draft
    assert.deepEqual(old,{action:'configure',base_config:original.config,config:{...original.config,qty:11}})
    assert.notEqual(old.base_config,original.config)
    await desk.update()
    assert.equal(latest.draft,old)
    desk.edit(latest.data.config,'qty',12)
    assert.equal(latest.draft.base_config,old.base_config)
    desk.edit(latest.data.config,'qty',11)
    assert.deepEqual(latest.draft,old)
    assert.ok(permitted(latest.data,'stop'))
    if (polled) {
      await desk.update()
      assert.equal(latest.data,saved)
      checkDraftLost(latest)
      assert.ok(permitted(latest.data,'stop'))
      desk.edit(original.config,'qty',12)
      assert.equal(latest.draft,null)
    }
    await desk.update(old)
    const expected = polled ? ['GET','GET','GET'] : ['GET','GET',old]
    assert.equal(latest.data,polled ? saved : null)
    for (const refresh of [false,true]) {
      if (refresh) {
        await desk.update()
        expected.push('GET')
        assert.equal(latest.data,saved)
        assert.ok(permitted(latest.data,'stop'))
      }
      assert.equal(latest.draft,null)
      assert.equal(latest.outcome,'conflict')
      assert.equal(controlNotice(latest,zh),'应用配置 · 配置已变更，本次修改未保存。请刷新并核实已保存的配置，再重新编辑。')
      assert.equal(controlNotice(latest,en),'Apply settings · Settings changed. Changes were not saved. Refresh, verify the saved settings and edit again.')
      assert.deepEqual(calls,expected)
    }
    await desk.update(old) // even a queued old submit cannot acquire B's baseline
    assert.deepEqual(calls,expected)
    desk.edit(latest.data.config,'qty',9)
    for (const t of [zh,en]) assert.equal(controlNotice(latest,t),null)
    await desk.update(latest.draft)
    assert.deepEqual(calls,[...expected,{action:'configure',base_config:saved.config,config:fresh.config}])
    assert.equal(latest.outcome,'confirmed')
    assert.equal(latest.draft,null)
    assert.equal(latest.data,fresh)
  })
}

test('save preserves the legacy baseline, refuses missing or substituted fields and checks the receipt',async () => {
  const original = snapshot()
  const config = {...original.config,max_shares:10}
  const saved = {...original,config:{...config,min_move_bps:0}}
  const desk = controlSequence(original,saved)
  await desk.update()
  const command = {action:'configure',config}
  await desk.update(command)
  for (const base_config of [null,{...original.config,min_move_bps:0},{...original.config,qty:false}])
    await desk.update({...command,base_config})
  assert.deepEqual(desk.calls,['GET'])
  desk.edit(original.config,'qty',2)
  desk.edit(original.config,null)
  assert.equal(desk.latest.draft,null)
  desk.edit(original.config,'max_shares',10)
  const edit = desk.latest.draft
  assert.equal(confirmed({...saved,config:{...config,min_move_bps:1}},edit),false)
  await assert.rejects(readResponse(edit,{status:409,json:async () => ({error:'OTHER'})}),/denied/)
  await desk.update(edit)
  assert.deepEqual(desk.calls,['GET',{...command,base_config:original.config}])
  assert.equal(desk.latest.outcome,'confirmed')
})

for (const late of ['conflict','success']) {
  test('emergency stop supersedes an in-flight save and its late '+late,async () => {
    const initial = pausedExit()
    const saved = {...initial,config:{...initial.config,qty:11},exit_id:'second'}
    const terminal = stopped('STOP')
    if (late === 'success') terminal.config = saved.config
    const calls = []
    let latest,finish
    const desk = controller(async command => {
      calls.push(command ?? 'GET')
      if (!command) return initial
      if (command.action === 'configure') return new Promise((resolve,reject) => {
        finish = () => late === 'success' ? resolve(saved) : reject(new Error('conflict'))
      })
      return terminal
    },state => {latest=state})
    await desk.update()
    desk.edit(initial.config,'qty',11)
    const save = latest.draft
    assert.ok(confirmed(readState(saved),save))
    const pending = desk.update(save)
    assert.equal(latest.outcome,'pending')
    await desk.update(save)
    await desk.update({action:'stop'})
    const receipt = latest
    assert.equal(receipt.outcome,'confirmed')
    finish()
    await pending
    assert.deepEqual(calls,['GET',save,{action:'stop'}])
    assert.equal(latest,receipt)
    assert.equal(latest.data.status,'STOPPED')
    assert.deepEqual(latest.data,terminal)
    assert.equal(latest.action,'stop')
    assert.equal(latest.outcome,'confirmed')
    assert.equal(controlNotice(latest,zh),'紧急停止 · 已确认')
    assert.equal(controlNotice(latest,en),'Emergency stop · Confirmed')
  })
}

test('a fresh edit cannot retire an unconfirmed emergency stop',async () => {
  const initial = pausedExit()
  const stop = {action:'stop'}
  const desk = controlSequence(initial,new Error('unknown'),initial)
  await desk.update()
  await desk.update(stop)
  await desk.update()
  desk.edit(initial.config,'qty',11)
  assert.equal(desk.latest.draft.config.qty,11)
  checkUnknownStop(desk.latest)
  assert.deepEqual(desk.calls,['GET',stop,'GET'])
})

function checkStartConflict(state) {
  assert.equal(state.outcome,'conflict')
  assert.equal(controlNotice(state,zh),'自动运行 · 配置已变更，未执行启动。请刷新并核实已保存的配置，勿重发。')
  assert.equal(controlNotice(state,en),'Start · Settings changed. Start was blocked. Refresh and verify the saved settings. Do not resubmit.')
}

test('a stale click cannot start the newer model from an intervening poll',async () => {
  const displayed = beforeStart('hold_only')
  const newer = beforeStart('offline')
  const desk = controlSequence(displayed,newer,displayed)
  await desk.update()
  const click = {action:'start',config:desk.latest.data.config}
  await desk.update()
  await desk.update(click)
  checkStartConflict(desk.latest)
  assert.deepEqual(desk.latest.data,newer)
  assert.equal(click.config.model,'hold_only')
  await desk.update({action:'start'})
  await desk.update({action:'start',config:{...newer.config,min_move_bps:null}})
  assert.deepEqual(desk.calls,['GET','GET'])
  desk.edit(newer.config,'qty','')
  checkStartConflict(desk.latest)
  await desk.update()
  checkDraftLost(desk.latest)
  assert.deepEqual(desk.calls,['GET','GET','GET'])
})

function checkDraftLost(state) {
  assert.equal(state.draft,null)
  assert.equal(state.draftLost,true)
  for (const t of [zh,en]) assert.equal(controlNotice(state,t),null)
  assert.equal(zh('draftLost'),'已保存的配置发生变化，旧草稿已清除。请刷新核实后重新编辑。')
  assert.equal(en('draftLost'),'Saved settings changed. The old draft was cleared. Refresh and verify before editing again.')
}

test('start conflict is distinct from control denial; refresh cannot resend or acknowledge it',async () => {
  const displayed = beforeStart('hold_only')
  const newer = beforeStart('offline')
  const changed = {status:409,json:async () => ({error:'CONFIG_CHANGED'})}
  const start = {action:'start',config:displayed.config}
  for (const command of [undefined,{action:'stop'},{action:'pause'},{action:'exit'}])
    await assert.rejects(readResponse(command,changed),/denied/)
  await assert.rejects(readResponse(start,{status:409,json:async () => ({error:'OTHER'})}),/denied/)
  await assert.rejects(readResponse(start,{status:400}),/denied/)
  const calls = []
  const tightened = {...newer,config:{...newer.config,max_shares:1}}
  const frames = [displayed,newer,tightened]
  let latest
  const desk = controller(async command => {
    calls.push(command ?? 'GET')
    if (command) return readResponse(command,changed)
    return frames.shift()
  },state => {latest=state})
  await desk.update()
  await desk.update(start)
  assert.deepEqual(calls,['GET',start])
  assert.equal(latest.data,null)
  checkStartConflict(latest)
  await desk.update()
  assert.equal(latest.data,newer)
  checkStartConflict(latest)
  assert.deepEqual(calls,['GET',start,'GET'])
  desk.edit(displayed.config,'qty',2) // stale render
  desk.edit(newer.config,'qty',newer.config.qty)
  desk.edit(newer.config,null)
  checkStartConflict(latest)
  desk.edit(newer.config,'qty',2)
  assert.equal(latest.draft.config.qty,2)
  assert.equal(latest.draftLost,false)
  for (const t of [zh,en]) assert.equal(controlNotice(latest,t),null)
  await desk.update()
  assert.equal(latest.data,tightened)
  checkDraftLost(latest)
  assert.deepEqual(calls,['GET',start,'GET','GET'])
})

test('start requires the exact displayed fields, including legacy threshold presence',async () => {
  const legacy = snapshot()
  const current = beforeStart('hold_only')
  for (const saved of [legacy,current]) {
    const config = Object.fromEntries(Object.entries(saved.config).reverse())
    const reply = {...saved,status:'RUNNING',allowed_actions:['pause','stop'],config}
    const desk = controlSequence(saved,reply)
    await desk.update()
    const start = {action:'start',config:saved.config}
    await desk.update(start)
    assert.deepEqual(desk.calls,['GET',start])
    assert.notEqual(desk.calls[1].config,saved.config)
    assert.equal(desk.latest.outcome,'confirmed')
    assert.ok(confirmed({...reply,status:'COMPLETE'},start))
    for (const key of ['qty','max_shares','max_order_minor','stop_loss_bps','min_move_bps']) {
      if (Object.hasOwn(config,key))
        assert.equal(confirmed({...reply,config:{...config,[key]:config[key]+1}},start),false,key)
    }
    const changed = {...config,min_move_bps:0}
    if (Object.hasOwn(config,'min_move_bps')) delete changed.min_move_bps
    assert.equal(confirmed({...reply,config:changed},start),false)
    assert.equal(confirmed(reply,{action:'start'}),false)
  }
})

test('a different receipt model cannot confirm start, completion or a resume stop',async () => {
  const initial = beforeStart('hold_only')
  const start = {action:'start',config:initial.config}
  for (const [status,allowed_actions,restoredActions] of [
    ['RUNNING',['pause','stop'],['pause','stop']],
    ['RUNNING',['pause','stop'],['pause']],
    ['COMPLETE',['stop'],['stop']],
    ['STOPPED',[],[]],
  ]) {
    const reply = {...beforeStart('offline'),status,allowed_actions,
      stop_reason:status === 'STOPPED' ? 'STOP_LOSS' : null}
    assert.equal(confirmed(reply,start),false)
    // Even a matching model on the recovery GET cannot acknowledge the original POST.
    const restored = {...reply,config:initial.config,allowed_actions:restoredActions}
    const canStopBeforeHide = allowed_actions.includes('stop')
    const canStopOnResume = restoredActions.includes('stop')
    const desk = controlSequence(initial,reply,reply,restored)
    function checkMismatch(data,stopAllowed) {
      assert.equal(desk.latest.data,data)
      assert.equal(desk.latest.stopAllowed,stopAllowed)
      assert.equal(desk.latest.action,'start')
      assert.equal(desk.latest.outcome,'unknown')
      assert.equal(desk.latest.reason,'CONFIG_CHANGED')
      assert.equal(controlNotice(desk.latest,zh),'自动运行 · 启动结果未知，回执配置不符。请刷新核实，勿重发。')
      assert.equal(controlNotice(desk.latest,en),'Start · Outcome unknown. Receipt settings differ. Refresh and verify. Do not resubmit.')
    }
    await desk.update()
    await desk.update(start)
    checkMismatch(reply,canStopBeforeHide)
    await desk.update()
    checkMismatch(reply,canStopBeforeHide)
    desk.suspend()
    checkMismatch(null,false)
    assert.deepEqual(desk.calls,['GET',start,'GET'])
    const read = desk.resume()
    assert.ok(desk.latest.busy)
    checkMismatch(null,false)
    await read
    checkMismatch(restored,canStopOnResume)
    assert.deepEqual(desk.calls,['GET',start,'GET','GET'])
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
  const start = {action:'start',config:latest.data.config}
  const previous = desk.update(start)
  assert.equal(latest.outcome,'pending')
  assert.equal(confirmedInputs(latest),null)
  await desk.update(start)
  await desk.update({action:'stop'})
  finish(snapshot('RUNNING'))
  await previous
  assert.deepEqual(seen,['start','stop'])
  assert.equal(latest.action,'stop')
  assert.equal(latest.outcome,'confirmed')
  assert.equal(latest.data.status,'STOPPED')
})

function checkReadNotice(state,error) {
  assert.equal(state.readError,error)
  assert.equal(readNotice(state.readError,zh),error === 'denied' ? '状态读取请求被拒' : null)
  assert.equal(readNotice(state.readError,en),error === 'denied' ? 'State read request denied' : null)
}

for (const [action,cn,english] of [
  ['start','自动运行','Start'],
  ['pause','暂停','Pause'],
  ['configure','应用配置','Apply settings'],
]) {
  const before = action === 'pause' ? bought() : pausedExit()
  const command = action === 'start' ? {action,config:before.config} : {action}
  const after = action === 'start' ? bought() : pausedExit()
  if (action === 'configure') {
    command.base_config = before.config
    command.config = {...before.config,stop_loss_bps:400}
    after.config = {...command.config}
    after.exit_id = 'second'
  }

  test(action+' stays unknown across a denied GET and a matching recovery snapshot',async () => {
    // The same snapshot would confirm a direct POST response.
    assert.ok(confirmed(after,command))
    const desk = controlSequence(before,new Error('unknown'),new Error('denied'),after)
    await desk.update()
    assert.deepEqual(desk.calls,['GET'])
    for (const [request,data,error,calls] of [
      [command,null,null,['GET',command]],
      [undefined,null,'denied',['GET',command,'GET']],
      [undefined,after,null,['GET',command,'GET','GET']],
    ]) {
      await desk.update(request)
      const {latest} = desk
      assert.deepEqual(desk.calls,calls)
      assert.equal(latest.data,data)
      assert.equal(latest.busy,false)
      assert.equal(latest.action,action)
      assert.equal(latest.outcome,'unknown')
      assert.equal(confirmedInputs(latest),null)
      assert.equal(controlNotice(latest,zh),cn+' · 结果未知，请先核对状态。')
      assert.equal(controlNotice(latest,en),english+' · Outcome unknown. Check the state before continuing.')
      checkReadNotice(latest,error)
      if (!data) {
        await desk.update(command)
        assert.deepEqual(desk.calls,calls)
      }
    }
  })

  test(action+' reports a direct POST denial as a control rejection',async () => {
    const desk = controlSequence(before,new Error('denied'),new Error('denied'),before)
    await desk.update()
    for (const [request,data,error] of [
      [command,null,null],[undefined,null,'denied'],[undefined,before,null],
    ]) {
      await desk.update(request)
      const {latest} = desk
      assert.equal(latest.data,data)
      assert.equal(latest.action,action)
      assert.equal(latest.outcome,'denied')
      assert.equal(controlNotice(latest,zh),cn+' · 请求失败 · 已拒绝')
      assert.equal(controlNotice(latest,en),english+' · Request failed · rejected')
      checkReadNotice(latest,error)
    }
    assert.deepEqual(desk.calls,['GET',command,'GET','GET'])
  })
}

test('a failed initial GET cannot create a control receipt',async () => {
  const ready = pausedExit()
  const desk = controlSequence(new Error('denied'),ready)
  for (const [data,error] of [[null,'denied'],[ready,null]]) {
    await desk.update()
    const {latest} = desk
    assert.equal(latest.data,data)
    assert.equal(latest.action,null)
    assert.equal(latest.outcome,null)
    checkReadNotice(latest,error)
    for (const t of [zh,en]) assert.equal(controlNotice(latest,t),null)
  }
  assert.deepEqual(desk.calls,['GET','GET'])
})

test('a missing acknowledgement cannot become success via a later poll',async () => {
  const stop = {action:'stop'}
  for (const [reply,after,cn,english] of [
    [503,stopped('STOP'),'已手动急停','Manual emergency stop'],
    [null,stopped('STOP'),'已手动急停','Manual emergency stop'],
    [null,bought(),'自动运行中','Running'],
  ]) {
    let latest
    const calls = []
    const frames = [bought(),after]
    const desk = controller(async command => {
      calls.push(command ?? 'GET')
      if (command && reply) return readResponse(command,Response.json({error:'STOP_UNCONFIRMED'},{status:reply}))
      if (command || !frames.length) throw new Error('offline')
      return frames.shift()
    },state => {latest=state})
    await desk.update()
    for (const [request,data,expected] of [
      [stop,null,['GET',stop]],
      [undefined,after,['GET',stop,'GET']],
      [undefined,null,['GET',stop,'GET','GET']],
    ]) {
      await desk.update(request)
      assert.equal(latest.data,data)
      assert.equal(latest.stopAllowed,data?.status === 'RUNNING')
      checkUnknownStop(latest)
      for (const t of [zh,en,zh]) {
        assert.deepEqual(runStatus(latest,t),data ?
          {title:'SIMULATOR / A · '+(t === zh ? cn : english),warning:null} :
          {title:t === zh ? '状态不可用' : 'State unavailable',warning:t === zh ?
            '模拟可能仍在运行。恢复更新后，请核实当前状态。' :
            'The simulation may still be running. Check its status when updates resume.'})
      }
      assert.deepEqual(calls,expected)
    }
  }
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

test('preserve risk inputs and enforce the configured market lot and threshold',async () => {
  assert.deepEqual(['0','001','100','999999999'].map(integerInput),[0,1,100,999999999])
  for (const raw of ['','1.0','1e2','-0','1000000000','9007199254740993'])
    assert.equal(integerInput(raw),raw)
  for (const t of [zh,en]) {
    assert.equal(integerFieldError('qty',integerInput('0'),'US-S',t),t === zh ?
      '请输入 1 至 999999999 股。' : 'Enter 1 to 999999999 shares.')
    assert.equal(integerFieldError('qty',1,'US-S',t),null)
    assert.equal(integerFieldError('qty',99,'HK-S',t),t('wholeShares'))
    assert.equal(integerFieldError('qty',99,'US-S',t),null)
    assert.equal(integerFieldError('qty',integerInput('1000000000'),'HK-S',t),t === zh ?
      '请输入 100 至 999999900 股，须为 100 股的整数倍。' : 'Enter 100 to 999999900 shares in lots of 100.')
    assert.equal(integerFieldError('max_shares',99,'HK-S',t),null)
    assert.equal(integerFieldError('max_order_minor',0,'US-S',t),t === zh ?
      '请输入 1 至 999999999 分（USD）。' : 'Enter 1 to 999999999 cents (USD).')
    assert.equal(integerFieldError('stop_loss_bps',0,'HK-S',t,500),t === zh ?
      '请输入 1 至 500 基点。' : 'Enter 1 to 500 basis points.')
    assert.equal(integerFieldError('min_move_bps',integerInput('1e-400'),'US-S',t),t('integerFormat'))
    for (const [key,value] of [['qty',100],['max_shares',1],['max_order_minor',999999999],
      ['min_move_bps',0],['min_move_bps',10000],['stop_loss_bps',500]])
      assert.equal(integerFieldError(key,value,'HK-S',t,500),null)
  }
  const config = {...snapshot().config,route:'HK-S',qty:200,min_move_bps:102}
  assert.equal(validConfig(config),true)
  assert.equal(validConfig({...config,qty:10}),false)
  assert.equal(validConfig({...config,qty:999_999_900}),true)
  assert.equal(validConfig({...config,qty:999_999_999}),false)
  assert.equal(validConfig({...config,qty:1_000_000_000}),false)
  assert.equal(validConfig({...config,max_shares:999_999_999}),true)
  assert.equal(validConfig({...config,max_shares:1_000_000_000}),false)
  assert.equal(validConfig({...config,min_move_bps:-1}),false)
  assert.equal(validConfig({...config,route:'HK-C'}),false)

  const data = pausedExit()
  const preview = patch => configConversions(data,{config:{...data.config,...patch}},en)
  assert.deepEqual(configConversions(data,null,zh),{
    max_order_minor:'已保存 · 5000.00 USD',stop_loss_bps:'已保存 · 5.00%',min_move_bps:'旧库默认值 · 0.00%',
  })
  assert.deepEqual(preview({route:'HK-S',min_move_bps:101}),{
    max_order_minor:'Draft · 5000.00 HKD',stop_loss_bps:'Draft · 5.00%',min_move_bps:'Draft · 1.01%',
  })
  assert.equal(preview({max_order_minor:1}).max_order_minor,'Draft · 0.01 USD')
  assert.equal(preview({min_move_bps:10000}).min_move_bps,'Draft · 100.00%')
  for (const [key,invalid] of [['max_order_minor',[0,1000000000]],['stop_loss_bps',[0,501]],
    ['min_move_bps',[-1,10001]]]) {
    for (const value of ['',null,undefined,1.5,...invalid])
      assert.equal(preview({[key]:value})[key],null)
  }

  // Each edit would equal the saved value after a lossy numeric conversion.
  const initial = beforeStart('offline')
  Object.assign(initial.config,{route:'HK-S',qty:100,max_shares:200,max_order_minor:500000})
  for (const [key,raw] of [['max_order_minor','500000.00000000001'],['min_move_bps','1e-400'],
    ['stop_loss_bps','500.00000000000001'],['qty','100.000000000000001'],['max_shares','200.000000000000001']]) {
    const desk = controlSequence(initial,structuredClone(initial))
    await desk.update()
    desk.edit(initial.config,key,integerInput(raw))
    const invalid = desk.latest.draft
    assert.equal(invalid.config[key],raw)
    assert.equal(canApplyConfig(initial,invalid.config),false)
    await desk.update()
    assert.equal(desk.latest.draft,invalid)
    for (const t of [zh,en]) {
      const values = configConversions(desk.latest.data,desk.latest.draft,t)
      if (Object.hasOwn(values,key)) assert.equal(values[key],null)
    }
    await desk.update(invalid)
    await desk.update({action:'start',config:initial.config})
    assert.deepEqual(desk.calls,['GET','GET'])
    assert.ok(desk.latest.stopAllowed)
    desk.edit(initial.config,key,integerInput(String(initial.config[key])))
    assert.equal(desk.latest.draft,null)
  }
})

for (const [problem,change] of [
  ['missing',fills => fills.pop()],
  ['duplicated under another execution ID',fills => fills.push({...fills[0],execution_id:'other-fill'})],
]) {
  test('a filled buy with its execution '+problem+' clears the desk until a valid poll',async () => {
    const before = pausedExit()
    assert.equal(Object.hasOwn(before.fills[0],'side'),false)
    assert.equal(readState(before),before)
    const bad = structuredClone(before)
    change(bad.fills)
    assert.throws(() => readState(bad),/unmatched/)

    const restored = structuredClone(before)
    restored.config.stop_loss_bps = 400
    restored.exit_id = 'second'
    const desk = controlSequence(before,bad,restored)
    const loosen = ({config}) => ({action:'configure',base_config:config,config:{...config,stop_loss_bps:config.stop_loss_bps+1}})
    await desk.update()
    assert.equal(desk.latest.data,before)
    assert.equal(desk.latest.readError,null)
    assert.equal(configLimits(desk.latest.data).stopCap,500)
    assert.ok(validConfig(loosen(before).config))
    assert.equal(canApplyConfig(desk.latest.data,loosen(before).config),false)
    assert.ok(permitted(desk.latest.data,'start'))
    assert.equal(exitProblem(desk.latest.data,sell.qty),null)
    await desk.update(loosen(before))
    assert.deepEqual(desk.calls,['GET'])

    await desk.update()
    assert.equal(desk.latest.data,null)
    assert.equal(desk.latest.readError,'unknown')
    assert.equal(confirmedInputs(desk.latest),null)
    for (const command of [loosen(before),{action:'start',config:before.config},sell,{action:'pause'},{action:'stop'}]) {
      assert.equal(permitted(desk.latest.data,command.action),false)
      await desk.update(command)
      assert.deepEqual(desk.calls,['GET','GET'])
      assert.equal(desk.latest.data,null)
      assert.equal(desk.latest.action,null)
      assert.equal(desk.latest.outcome,null)
    }

    await desk.update()
    assert.equal(desk.latest.data,restored)
    assert.equal(desk.latest.readError,null)
    assert.equal(configLimits(desk.latest.data).stopCap,400)
    assert.ok(permitted(desk.latest.data,'configure'))
    assert.ok(canApplyConfig(desk.latest.data,{...restored.config,max_shares:201}))
    assert.equal(canApplyConfig(desk.latest.data,loosen(restored).config),false)
    await desk.update(loosen(restored))
    assert.equal(desk.latest.data,restored)
    assert.deepEqual(desk.calls,['GET','GET','GET'])
  })
}

test('the first quote locks the market, but a rejected buy does not cap the stop',async () => {
  const opening = pausedExit()
  const empty = {...opening,quotes:[],orders:[],fills:[],metrics:[],allowed_actions:['configure','start','stop'],
    config:{...opening.config,max_order_minor:9999},
    accounts:opening.accounts.map(a => ({...a,cash_minor:1000000,shares:0}))}
  const quoted = {...empty,quotes:opening.quotes,
    orders:[{...opening.orders[0],status:'REJECTED',reason:'LIMIT_EXCEEDED'}]}
  const other = {...empty.config,route:'HK-S',qty:200}
  const looser = {...empty.config,stop_loss_bps:501}
  const frames = [empty,quoted,{...quoted,config:looser}]
  const calls = []
  let latest
  const desk = controller(async command => {
    calls.push(command)
    return frames.shift()
  },state => {latest=state})
  await desk.update()
  const oddLot = {...empty.config,route:'HK-S'}
  assert.equal(oddLot.qty,10)
  assert.equal(canApplyConfig(latest.data,oddLot),false)
  await desk.update({action:'configure',base_config:empty.config,config:oddLot})
  assert.deepEqual(calls,[undefined])
  assert.equal(latest.data,empty)
  assert.equal(oddLot.qty,10)
  assert.ok(canApplyConfig(latest.data,{...oddLot,qty:100}))
  assert.ok(canApplyConfig(latest.data,other))
  const quoteOnly = {...empty,quotes:opening.quotes}
  assert.equal(canApplyConfig(quoteOnly,other),false)
  assert.ok(canApplyConfig(quoteOnly,looser))
  await desk.update()
  await desk.update({action:'configure',base_config:quoted.config,config:other})
  assert.deepEqual(calls,[undefined,undefined])
  assert.equal(latest.data,quoted)
  await desk.update({action:'configure',base_config:quoted.config,config:looser})
  assert.deepEqual(calls,[undefined,undefined,{action:'configure',base_config:quoted.config,config:looser}])
  assert.equal(latest.outcome,'confirmed')
})

test('the last confirmed stop caps drafts and local rejection preserves the paused desk',async () => {
  const before = pausedExit()
  const tighter = {...before.config,stop_loss_bps:400}
  const frames = [before,{...before,config:tighter}]
  const posts = []
  let latest
  const desk = controller(async command => {
    if (command) posts.push(command)
    if (!frames.length) throw new Error('denied')
    return frames.shift()
  },state => {latest=state})
  await desk.update()
  const apply = (base_config,config) => desk.update({action:'configure',base_config,config})
  const draft = {...before.config,max_order_minor:10000}
  assert.ok(canApplyConfig(latest.data,draft))
  for (const field of ['qty','max_shares','max_order_minor']) {
    assert.ok(canApplyConfig(latest.data,{...before.config,[field]:999_999_999}))
    const oversized = {...before.config,[field]:1_000_000_000}
    await apply(before.config,oversized)
    assert.deepEqual(posts,[])
    assert.equal(latest.data,before)
    assert.throws(() => readState({...before,config:oversized}),/state/)
  }
  await apply(before.config,{...draft,stop_loss_bps:501})
  await apply(before.config,{...draft,route:'HK-S',qty:200})
  assert.deepEqual(posts,[])
  assert.equal(latest.data,before)
  assert.equal(latest.outcome,null)
  await apply(before.config,tighter)
  assert.equal(latest.outcome,'confirmed')
  await apply(tighter,{...tighter,stop_loss_bps:500})
  assert.deepEqual(posts,[{action:'configure',base_config:before.config,config:tighter}])
  assert.equal(latest.data.config.stop_loss_bps,400)
  assert.ok(permitted(latest.data,'exit'))
  assert.ok(permitted(latest.data,'stop'))
  await apply(tighter,{...tighter,max_order_minor:10000})
  assert.equal(posts.length,2)
  assert.equal(latest.outcome,'denied')
  assert.equal(latest.data,null)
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
  await desk.update({action:'start',config:snapshot().config})
  assert.equal(count,1)
})
