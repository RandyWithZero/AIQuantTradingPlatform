import assert from 'node:assert/strict'
import test from 'node:test'
import {BacktestEngineUnavailable,backtestFailure,displayRows,equityRows,readBacktest,resultRows,tradeRows,validInputs} from './backtest.mjs'
import {translator} from './messages.mjs'
import {integerInput} from './state.mjs'
import {readReplay} from './strategy-replay.mjs'

const config = {'US-S':{qty:10,min_move_bps:0},'HK-S':{qty:100,min_move_bps:0}}
const usPoints = (bar,quote) => [
  {at:'2026-03-06T14:33:00.002Z',equity_minor:bar},{at:'2026-03-06T14:33:01.002Z',equity_minor:quote},
]
const hkPoints = (bar,quote) => [
  {at:'2026-01-05T05:01:00.002Z',equity_minor:bar},{at:'2026-01-05T05:01:01.002Z',equity_minor:quote},
]
const us = {strategy:'trend-2-v1',route:'US-S',currency:'USD',buy_outcome:'FILLED',net_minor:1760,return_bps:18,
  drawdown_points:usPoints(997880,1001760),
  fees_minor:200,max_drawdown_bps:21,closed_trades:1,win_rate_bps:10000,initial_minor:1000000,trades:[
    {side:'BUY',qty:10,at:'2026-03-06T14:32:01.002Z',price_minor:10102,fee_minor:100},
    {side:'SELL',qty:10,at:'2026-03-06T14:33:01.002Z',price_minor:10298,fee_minor:100},
  ]}
const hk = {...us,route:'HK-S',currency:'HKD',net_minor:7800,return_bps:78,max_drawdown_bps:16,
  drawdown_points:hkPoints(998400,1007800),trades:[
  {side:'BUY',qty:100,at:'2026-01-05T05:00:01.002Z',price_minor:1010,fee_minor:100},
  {side:'SELL',qty:100,at:'2026-01-05T05:01:01.002Z',price_minor:1090,fee_minor:100},
]}
const result = {mode:'BACKTEST',config,metrics:[us,hk]}
const engine = {name:'bt',version:'1.4.1'}
const zh = translator('zh-CN')
const en = translator('en')

for (const route of ['US-S','HK-S']) {
  test(route+' strategy replay uses all saved fields and separates HOLD, limit rejection and fill',() => {
    const usd = route === 'US-S'
    const minute = '2026-03-09T'+(usd ? '13:30' : '05:00')
    const saved = {strategy:'demo',model:'offline',route,qty:usd ? 10 : 200,min_move_bps:101,
      max_shares:200,max_order_minor:usd ? 10000 : 400000,stop_loss_bps:500}
    const first = {route,model:'offline',currency:usd ? 'USD' : 'HKD',at:minute+':00.000Z',
      action:'BUY',min_move_bps:101,price_minor:usd ? 1000 : 2000,reference_minor:usd ? 990 : 1980}
    const fill = {mode:'STRATEGY_REPLAY',config:saved,first_frame:first,outcome:'FILLED',reason:null,
      shares:saved.qty,fees_minor:100,net_minor:usd ? -600 : -20100,end_reason:'STOP_LOSS',
      end_at:minute+':03.000Z',end_price_minor:usd ? 950 : 1900}
    const rejected = {...fill,config:{...saved,max_order_minor:saved.max_order_minor-1},
      outcome:'REJECTED',reason:'LIMIT_EXCEEDED',shares:0,fees_minor:0,net_minor:0,
      end_reason:'COMPLETE',end_at:minute+':04.000Z',end_price_minor:usd ? 940 : 1880}
    const hold = {...rejected,config:{...saved,min_move_bps:102},outcome:'HOLD',reason:null,
      first_frame:{...first,min_move_bps:102,action:'HOLD'}}
    const selected = {...saved,model:'hold_only'}
    const passive = {...hold,config:selected,first_frame:{...first,model:'hold_only',action:'HOLD'}}
    assert.throws(() => readReplay(fill,selected),/replay settings/)
    assert.throws(() => readReplay(passive,saved),/replay settings/)
    assert.throws(() => readReplay({...fill,config:selected},selected),/replay quotes/)
    for (const data of [fill,rejected]) {
      const config = {...data.config,model:'hold_only'}
      assert.throws(() => readReplay({...data,config,first_frame:{...first,model:'hold_only'}},config),/replay outcome/)
    }
    for (const data of [fill,rejected,hold,passive]) {
      assert.equal(readReplay(data,data.config),data)
      for (const key of ['fees_minor','net_minor','shares','end_at','end_price_minor','first_frame'])
        assert.throws(() => readReplay({...data,[key]:null},data.config))
    }
    // The echo also carries the tighter limit. Only the claimed fill is stale.
    for (const config of [rejected.config,{...saved,max_shares:saved.qty-1}]) {
      assert.throws(() => readReplay({...fill,config},config),/replay limits/)
      const denied = {...rejected,config}
      assert.equal(readReplay(denied,config),denied)
    }
    const exact = {...fill,config:{...saved,max_shares:saved.qty}}
    assert.equal(readReplay(exact,exact.config),exact)
    // fee_room: gross fits both caps but leaves nothing for the 100 minor-unit fee.
    const qty = usd ? 1000 : 500
    const fullCash = {...saved,qty,max_shares:qty,max_order_minor:1_000_000}
    const unfunded = {...fill,config:fullCash,shares:qty,net_minor:-50100}
    assert.throws(() => readReplay(unfunded,fullCash),/replay cash/)
    const denied = {...rejected,config:fullCash}
    assert.equal(readReplay(denied,fullCash),denied)
    assert.throws(() => readReplay({...fill,net_minor:0},saved),/replay net/)
    assert.throws(() => readReplay({...fill,fees_minor:101},saved),/replay outcome/)
    for (const patch of [{end_reason:'COMPLETE'},{end_at:hold.end_at},{end_price_minor:hold.end_price_minor}])
      assert.throws(() => readReplay({...fill,...patch},saved),/replay endpoint/)
    for (const patch of [{at:hold.end_at},{price_minor:first.price_minor+5},{reference_minor:first.reference_minor+5}])
      assert.throws(() => readReplay({...fill,first_frame:{...first,...patch}},saved),/replay quotes/)

    const early = {...fill,config:{...saved,stop_loss_bps:100},end_at:minute+':02.000Z',
      end_price_minor:usd ? 990 : 1980,net_minor:usd ? -200 : -4100}
    const lastStop = {...fill,config:{...saved,stop_loss_bps:600},end_at:hold.end_at,
      end_price_minor:hold.end_price_minor,net_minor:usd ? -700 : -24100}
    const complete = {...lastStop,config:{...saved,stop_loss_bps:601},end_reason:'COMPLETE'}
    for (const data of [early,lastStop,complete]) assert.equal(readReplay(data,data.config),data)
    assert.throws(() => readReplay({...lastStop,config:saved},saved),/replay endpoint/)
    assert.throws(() => readReplay({...lastStop,end_reason:'COMPLETE'},lastStop.config),/replay endpoint/)
    assert.throws(() => readReplay({...complete,end_reason:'STOP_LOSS'},complete.config),/replay endpoint/)
    for (const key of Object.keys(saved)) {
      const other = {...saved,[key]:typeof saved[key] === 'string' ? 'other' : saved[key]+1}
      assert.throws(() => readReplay({...fill,config:other},saved))
    }
    const legacy = {...saved}
    delete legacy.min_move_bps
    const zero = {...fill,config:{...legacy,min_move_bps:0},first_frame:{...first,min_move_bps:0}}
    assert.equal(readReplay(zero,legacy),zero)
    assert.throws(() => readReplay({...zero,config:legacy},legacy))
    for (const invalid of [result,{...fill,first_frame:{...first,currency:usd ? 'HKD' : 'USD'}},
      {...fill,first_frame:{...first,min_move_bps:0}},{...fill,shares:0},{...fill,fees_minor:0},
      {...rejected,reason:null},{...hold,first_frame:{...hold.first_frame,action:'BUY'}},
      {...hold,end_reason:'STOP_LOSS'},{...hold,net_minor:-1}])
      assert.throws(() => readReplay(invalid,invalid.config))
  })
}

test('two local stock inputs only, no account settings or option routes',() => {
  assert.ok(validInputs(config))
  for (const [key,raw] of [['qty','100.000000000000001'],['min_move_bps','1e-400']]) {
    const edited = {...config['HK-S'],[key]:integerInput(raw)}
    assert.equal(validInputs({...config,'HK-S':edited}),false)
    edited[key] = integerInput(String(config['HK-S'][key]))
    assert.deepEqual(edited,config['HK-S'])
  }
  for (const patch of [{qty:99},{qty:0},{qty:1e9},{min_move_bps:10001},{min_move_bps:false},{account_id:'A'}])
    assert.equal(validInputs({...config,'HK-S':{...config['HK-S'],...patch}}),false)
  assert.equal(validInputs({...config,'US-S':{qty:1.5,min_move_bps:0}}),false)
  assert.equal(validInputs({...config,'US-C':config['US-S']}),false)
})

async function rejectChangedMetric(valid,field,value) {
  for (const index of [0,1]) {
    const changed = structuredClone(valid)
    changed.metrics[index][field] = value
    await assert.rejects(readBacktest(Response.json(changed),valid.config),/backtest row/,
      valid.metrics[index].route+' '+field)
  }
}

test('format both markets on success and distinguish engine failure from other responses',async () => {
  const {rows,engine:source} = await readBacktest(Response.json({...result,engine}),config)
  assert.deepEqual(source,engine)
  for (const invalid of [undefined,null,'bt',[engine],{},{name:'bt'},{version:'1.4.1'},
    {...engine,name:'trend-2-v1'},{...engine,version:'1.4.0'},{...engine,version:['1.4.1']},
    {...engine,extra:true}]) {
    const report = await readBacktest(Response.json({...result,engine:invalid}),config)
    assert.deepEqual(report,{rows:result.metrics,engine:null})
  }
  await assert.rejects(readBacktest(Response.json({...result,engine,metrics:[us]}),config),/backtest/)
  assert.deepEqual(displayRows(rows,en),[
    ['US-S','USD','Bought','17.60','0.18%','2.00','0.21%',1,'100.00%'],
    ['HK-S','HKD','Bought','78.00','0.78%','2.00','0.16%',1,'100.00%'],
  ])
  assert.deepEqual(displayRows(rows,zh).map(row => row[2]),['已买入','已买入'])
  assert.deepEqual(rows.map(m => m.initial_minor),[1000000,1000000])
  for (const t of [en,zh]) assert.deepEqual(rows.map(m => equityRows(m,t).map(row => row[1])),[
    ['10000.00 USD','9978.80 USD','10017.60 USD'],
    ['10000.00 HKD','9984.00 HKD','10078.00 HKD'],
  ])
  await rejectChangedMetric(result,'initial_minor',200000)
  await rejectChangedMetric(result,'return_bps',19)
  for (const [index,[bps,drawdown,points]] of [
    [88,106,usPoints(197880,201760)],[390,80,hkPoints(198400,207800)],
  ].entries()) {
    const changed = structuredClone(result)
    Object.assign(changed.metrics[index],{initial_minor:200000,max_drawdown_bps:drawdown,drawdown_points:points})
    await assert.rejects(readBacktest(Response.json(changed),config),/backtest row/)
    changed.metrics[index].return_bps = bps
    assert.deepEqual(await readBacktest(Response.json(changed),config),{rows:changed.metrics,engine:null})
  }
  const even = {...us,initial_minor:200000,net_minor:0,return_bps:0,win_rate_bps:0,
    drawdown_points:usPoints(197880,200000),max_drawdown_bps:106,
    trades:[us.trades[0],{...us.trades[1],price_minor:10122}]}
  const adjusted = resultRows({...result,metrics:[even,hk]},config)
  assert.equal(adjusted[0].initial_minor,200000)
  assert.equal(tradeRows(adjusted[0],en)[1][3],'101.22 USD')
  assert.equal(displayRows(adjusted,en)[0][3],'0.00')
  for (const [t,buy,sell] of [[en,'Buy','Sell'],[zh,'买入','卖出']]) {
    assert.deepEqual(tradeRows(rows[0],t),[
      [buy,10,'2026-03-06T14:32:01.002Z','101.02 USD','1.00 USD'],
      [sell,10,'2026-03-06T14:33:01.002Z','102.98 USD','1.00 USD'],
    ])
    assert.deepEqual(tradeRows(rows[1],t),[
      [buy,100,'2026-01-05T05:00:01.002Z','10.10 HKD','1.00 HKD'],
      [sell,100,'2026-01-05T05:01:01.002Z','10.90 HKD','1.00 HKD'],
    ])
  }
  await rejectChangedMetric(result,'buy_outcome','CASH')
  await rejectChangedMetric(result,'initial_minor',undefined)
  await rejectChangedMetric(result,'initial_minor',100)
  await rejectChangedMetric(result,'drawdown_points',undefined)
  await rejectChangedMetric(result,'max_drawdown_bps',null)
  await rejectChangedMetric(result,'trades',[])
  for (const [index,market] of result.metrics.entries()) {
    const [bar,quote] = market.drawdown_points
    for (const points of [[bar],[quote,bar],result.metrics[1-index].drawdown_points,
      [{...bar,equity_minor:null},quote],[bar,{...quote,equity_minor:quote.equity_minor+1}],
      [{...bar,equity_minor:bar.equity_minor+100},quote]]) {
      const changed = structuredClone(result)
      changed.metrics[index].drawdown_points = points
      await assert.rejects(readBacktest(Response.json(changed),config),/backtest row/)
    }
    const [buy,sell] = market.trades
    // Keep both trades and their fees. Null out the dependent metrics as the API would.
    const missingQuote = {drawdown_points:[bar,{...quote,equity_minor:null}],
      net_minor:null,return_bps:null,max_drawdown_bps:null}
    for (const [reason,patch] of [
      ['missing bar',{drawdown_points:[{...bar,equity_minor:null},quote],max_drawdown_bps:null}],
      ['missing quote',missingQuote],
      ['sale at bar time',{trades:[buy,{...sell,at:bar.at}]}],
    ]) {
      const changed = structuredClone(result)
      Object.assign(changed.metrics[index],patch)
      await assert.rejects(readBacktest(Response.json(changed),config),/backtest row/,market.route+' '+reason)
    }
    const open = structuredClone(result)
    Object.assign(open.metrics[index],missingQuote,{trades:[buy],fees_minor:100,closed_trades:0,win_rate_bps:null})
    assert.deepEqual(await readBacktest(Response.json(open),config),{rows:open.metrics,engine:null})
    const offQuote = new Date(Date.parse(buy.at)+1).toISOString()
    assert.ok(Date.parse(offQuote) < Date.parse(sell.at))
    for (const [base,at,reason] of [
      [result,result.metrics[1-index].trades[0].at,'buy at other market quote'],
      [result,offQuote,'buy one millisecond off quote before sale'],
      [open,offQuote,'open buy one millisecond off quote'],
      [open,new Date(Date.parse(quote.at)+1).toISOString(),'open buy after last quote'],
    ]) {
      const changed = structuredClone(base)
      changed.metrics[index].trades[0].at = at
      await assert.rejects(readBacktest(Response.json(changed),config),/backtest row/,market.route+' '+reason)
    }
    for (const patch of [{side:'BUY'},{qty:buy.qty+1},{fee_minor:99},{at:buy.at},
      {at:sell.at.replace('.002Z','Z')},{price_minor:sell.price_minor+1}]) {
      const changed = structuredClone(result)
      Object.assign(changed.metrics[index].trades[1],patch)
      await assert.rejects(readBacktest(Response.json(changed),config),/backtest row/)
    }
  }
  const failure = {error:'BACKTEST_ENGINE_UNAVAILABLE'}
  for (const [reason,key] of [['RUNNING','backtestNowPaused'],['STATUS_UNAVAILABLE','backtestStatusError'],
    ['DEPENDENCY_UNAVAILABLE','backtestDependencyError'],['RECONCILIATION_FAILED','backtestReconciliationError']]) {
    const response = Response.json({...failure,reason,detail:'private'},{status:503})
    await assert.rejects(readBacktest(response,config),error => {
      assert.ok(error instanceof BacktestEngineUnavailable)
      assert.equal(error.reason,reason)
      for (const t of [zh,en]) {
        assert.equal(backtestFailure(error.reason,'PAUSED',t),t(key))
        assert.equal(backtestFailure(error.reason,'RUNNING',t),reason === 'RUNNING' ? t('backtestRunningError') : t(key))
        assert.equal(backtestFailure(error.reason,'REVIEW',t),reason === 'RUNNING' ? t('backtestVerifyStatus') : t(key))
      }
      return true
    })
  }
  for (const reason of [undefined,null,'private','constructor','running','RUNNING ',['RUNNING'],{code:'RUNNING'},1]) {
    await assert.rejects(readBacktest(Response.json({...failure,reason},{status:503}),config),error => {
      assert.ok(error instanceof BacktestEngineUnavailable)
      assert.equal(error.reason,null)
      assert.equal(error.message,failure.error)
      for (const t of [zh,en]) assert.equal(backtestFailure(error.reason,'PAUSED',t),t('backtestError'))
      return true
    })
  }
  const running = {...failure,reason:'RUNNING'}
  for (const response of [Response.json(running,{status:400}),Response.json({...running,error:'OTHER'},{status:503}),
    Response.json({reason:'RUNNING'},{status:503}),new Response('unavailable',{status:503}),Response.json(running)])
    await assert.rejects(readBacktest(response,config),error => !(error instanceof BacktestEngineUnavailable))
})

test('identical zero metrics retain the buy outcome of each market in both languages',async () => {
  const zero = {net_minor:0,return_bps:0,fees_minor:0,max_drawdown_bps:0,closed_trades:0,win_rate_bps:null,trades:[]}
  for (const [qty,hkQty,bps,codes,chinese,english] of [
    [100,1100,0,['CASH','DEPTH'],['现金不足','深度不足'],['Insufficient cash','Insufficient market depth']],
    [10,100,102,['NOT_TRIGGERED','NOT_TRIGGERED'],['未触发买入','未触发买入'],['Buy not triggered','Buy not triggered']],
    [10,100,0,['MISSING','NOT_VISIBLE'],['未成交','未成交'],['Unfilled','Unfilled']],
    [10,100,0,['UNFILLED','WRONG_SLOT'],['未成交','未成交'],['Unfilled','Unfilled']],
  ]) {
    const sent = {'US-S':{qty,min_move_bps:bps},'HK-S':{qty:hkQty,min_move_bps:bps}}
    const metrics = [us,hk].map((m,i) => ({...m,...zero,buy_outcome:codes[i],
      drawdown_points:m.drawdown_points.map(point => ({...point,equity_minor:m.initial_minor}))}))
    const report = {...result,config:sent,metrics,engine}
    const {rows,engine:source} = await readBacktest(Response.json(report),sent)
    assert.deepEqual(source,engine)
    await rejectChangedMetric(report,'buy_outcome','FILLED')
    await rejectChangedMetric(report,'trades',[us.trades[0]])
    await rejectChangedMetric(report,'net_minor',1760)
    await rejectChangedMetric(report,'return_bps',18)
    await rejectChangedMetric(report,'max_drawdown_bps',21)
    for (const [t,labels] of [[zh,chinese],[en,english]]) {
      assert.deepEqual(rows.map(m => tradeRows(m,t)),[[],[]])
      for (const m of rows) assert.deepEqual(equityRows(m,t).map(row => row[1]),Array(3).fill('10000.00 '+m.currency))
      assert.deepEqual(displayRows(rows,t),[
        ['US-S','USD',labels[0],'0.00','0.00%','0.00','0.00%',0,''],
        ['HK-S','HKD',labels[1],'0.00','0.00%','0.00','0.00%',0,''],
      ])
    }
  }
})

test('closed loss, no close and missing valuation have distinct cells',() => {
  const loss = {...us,net_minor:-4,return_bps:0,max_drawdown_bps:3,win_rate_bps:0,
    drawdown_points:usPoints(999698,999996),trades:us.trades.map(trade => ({...trade,qty:1}))}
  const empty = {...hk,buy_outcome:'NOT_TRIGGERED',net_minor:0,return_bps:0,fees_minor:0,max_drawdown_bps:0,
    closed_trades:0,win_rate_bps:null,trades:[],drawdown_points:hkPoints(1000000,1000000)}
  const sent = {'US-S':{qty:1,min_move_bps:0},'HK-S':{qty:100,min_move_bps:102}}
  const rows = resultRows({...result,config:sent,metrics:[loss,empty]},sent)
  const late = {...empty,buy_outcome:'FILLED',net_minor:null,return_bps:null,max_drawdown_bps:null,
    fees_minor:100,trades:[hk.trades[0]],drawdown_points:hkPoints(998400,null)}
  const open = resultRows({...result,metrics:[us,late]},config)
  // A higher bar becomes the denominator for the subsequent drop to the initial value.
  const peak = {...late,net_minor:0,return_bps:0,max_drawdown_bps:196,drawdown_points:hkPoints(1020000,1000000)}
  assert.equal(resultRows({...result,metrics:[us,peak]},config)[1].max_drawdown_bps,196)
  assert.throws(() => resultRows({...result,metrics:[us,{...peak,max_drawdown_bps:200}]},config),/backtest row/)
  for (const [initial_minor,net_minor,expected,wrong] of [
    // Exact ties at ±2.5 and ±3.5 bps.
    [2000000,500,2,3],[2000000,700,4,3],[2000000,-500,-2,-3],[2000000,-700,-4,-3],
    // 2 * net * 10000 is one below 3 * initial. Floating division would give 1.5.
    [6_666_666_666_666_667,1_000_000_000_000,1,2],
  ]) {
    const marked = {...late,initial_minor,net_minor,return_bps:expected,drawdown_points:hkPoints(null,initial_minor+net_minor)}
    assert.equal(resultRows({...result,metrics:[us,marked]},config)[1].return_bps,expected)
    assert.throws(() => resultRows({...result,metrics:[us,{...marked,return_bps:wrong}]},config),/backtest row/)
  }
  const unknown = resultRows({...result,config:sent,metrics:[loss,{...empty,net_minor:null,return_bps:null,
    drawdown_points:hkPoints(1000000,null),max_drawdown_bps:null}]},sent)
  const noDrawdownMark = resultRows({...result,config:sent,metrics:[loss,{...empty,max_drawdown_bps:null,
    drawdown_points:hkPoints(null,1000000)}]},sent)
  // A missing final bar prevents the sale, but the last quote still marks the open purchase.
  const missingBar = resultRows({...result,metrics:[
    {...us,trades:[us.trades[0]],closed_trades:0,win_rate_bps:null,fees_minor:100,net_minor:1880,
      return_bps:19,max_drawdown_bps:null,drawdown_points:usPoints(null,1001880)},
    {...late,net_minor:8900,return_bps:89,drawdown_points:hkPoints(null,1008900)},
  ]},config)
  for (const row of [{...late,return_bps:0},{...late,fees_minor:200},{...late,win_rate_bps:0},{...late,trades:hk.trades}])
    assert.throws(() => resultRows({...result,metrics:[us,row]},config),/backtest row/)
  for (const metrics of [[loss,{...empty,fees_minor:100}],[{...loss,win_rate_bps:10000},empty]])
    assert.throws(() => resultRows({...result,config:sent,metrics},sent),/backtest row/)
  for (const [t,bought,noSignal] of [[zh,'已买入','未触发买入'],[en,'Bought','Buy not triggered']]) {
    assert.deepEqual(displayRows(rows,t),[
      ['US-S','USD',bought,'−0.04','0.00%','2.00','0.03%',1,'0.00%'],
      ['HK-S','HKD',noSignal,'0.00','0.00%','0.00','0.00%',0,''],
    ])
    assert.deepEqual(displayRows(open,t)[1],['HK-S','HKD',bought,'—','—','1.00','—',0,''])
    assert.deepEqual(tradeRows(open[1],t),[
      [t === zh ? '买入' : 'Buy',100,'2026-01-05T05:00:01.002Z','10.10 HKD','1.00 HKD'],
    ])
    assert.deepEqual(displayRows(unknown,t)[1],['HK-S','HKD',noSignal,'—','—','0.00','—',0,''])
    assert.deepEqual(displayRows(noDrawdownMark,t)[1],['HK-S','HKD',noSignal,'0.00','0.00%','0.00','—',0,''])
    assert.deepEqual(displayRows(missingBar,t).map(row => row.slice(3,7)),[
      ['18.80','0.19%','1.00','—'],['89.00','0.89%','1.00','—'],
    ])
    const labels = t === zh ? ['起始资金','末根闭合线','末笔报价'] : ['Starting capital','Last closed bar','Last quote']
    for (const [i,amount] of ['10018.80 USD','10089.00 HKD'].entries()) {
      const m = missingBar[i]
      assert.deepEqual(equityRows(m,t),[
        [labels[0],'10000.00 '+m.currency],
        [labels[1],'—',m.drawdown_points[0].at],
        [labels[2],amount,m.drawdown_points[1].at],
      ])
    }
    assert.deepEqual(equityRows(open[1],t).slice(1),[
      [labels[1],'9984.00 HKD','2026-01-05T05:01:00.002Z'],[labels[2],'—','2026-01-05T05:01:01.002Z'],
    ])
  }
})

test('reject a mismatched echo, missing market or inconsistent closed sample as a whole',() => {
  const other = {...config,'HK-S':{qty:200,min_move_bps:0}}
  assert.throws(() => resultRows(result,other))
  assert.throws(() => resultRows({...result,mode:'SIMULATOR'},config))
  for (const buy_outcome of [undefined,null,'',' ',0,['FILLED']])
    assert.throws(() => resultRows({...result,metrics:[us,{...hk,buy_outcome}]},config),/backtest row/)
  for (const metrics of [[us],[hk,us],[us,us],[us,{...hk,currency:'USD'}],
    [us,{...hk,fees_minor:199}],[us,{...hk,closed_trades:2}],[us,{...hk,win_rate_bps:5000}],
    [us,{...hk,win_rate_bps:0}],
    [us,{...hk,closed_trades:0}],[us,{...hk,win_rate_bps:null}],[us,{...hk,win_rate_bps:10001}],
    [us,{...hk,fees_minor:null}],[us,{...hk,return_bps:null}]])
    assert.throws(() => resultRows({...result,metrics},config))
})
