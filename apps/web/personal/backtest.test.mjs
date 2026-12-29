import assert from 'node:assert/strict'
import test from 'node:test'
import {resultRows,validInputs} from './backtest.mjs'

const config = {'US-S':{qty:10,min_move_bps:0},'HK-S':{qty:100,min_move_bps:0}}
const us = {strategy:'trend-2-v1',route:'US-S',currency:'USD',net_minor:1760,return_bps:18,
  fees_minor:200,max_drawdown_bps:21,closed_trades:1,win_rate_bps:10000}
const hk = {...us,route:'HK-S',currency:'HKD',net_minor:7800,return_bps:78,max_drawdown_bps:16}
const result = {mode:'BACKTEST',config,metrics:[us,hk]}

test('two local stock inputs only, no account settings or option routes',() => {
  assert.ok(validInputs(config))
  for (const patch of [{qty:99},{qty:0},{qty:1e9},{min_move_bps:10001},{min_move_bps:false},{account_id:'A'}])
    assert.equal(validInputs({...config,'HK-S':{...config['HK-S'],...patch}}),false)
  assert.equal(validInputs({...config,'US-S':{qty:1.5,min_move_bps:0}}),false)
  assert.equal(validInputs({...config,'US-C':config['US-S']}),false)
})

test('format the two replay rows without FX or a second fee deduction',() => {
  assert.deepEqual(resultRows(result,config),[
    ['US-S','USD','17.60','0.18%','2.00','0.21%',1,'100.00%'],
    ['HK-S','HKD','78.00','0.78%','2.00','0.16%',1,'100.00%'],
  ])
})

test('closed loss, no close and missing valuation have distinct cells',() => {
  const loss = {...us,net_minor:-4,return_bps:0,max_drawdown_bps:3,win_rate_bps:0}
  const empty = {...hk,net_minor:0,return_bps:0,fees_minor:0,max_drawdown_bps:0,closed_trades:0,win_rate_bps:null}
  const sent = {'US-S':{qty:1,min_move_bps:0},'HK-S':{qty:100,min_move_bps:102}}
  const rows = resultRows({...result,config:sent,metrics:[loss,empty]},sent)
  assert.deepEqual(rows[0],['US-S','USD','−0.04','0.00%','2.00','0.03%',1,'0.00%'])
  assert.deepEqual(rows[1].slice(2),['0.00','0.00%','0.00','0.00%',0,''])
  const late = {...empty,net_minor:null,return_bps:null,max_drawdown_bps:null,fees_minor:100}
  assert.deepEqual(resultRows({...result,metrics:[us,late]},config)[1].slice(2),['—','—','1.00','—',0,''])
})

test('reject a mismatched echo, missing market or inconsistent closed sample as a whole',() => {
  const other = {...config,'HK-S':{qty:200,min_move_bps:0}}
  assert.throws(() => resultRows(result,other))
  assert.throws(() => resultRows({...result,mode:'SIMULATOR'},config))
  for (const metrics of [[us],[hk,us],[us,us],[us,{...hk,currency:'USD'}],
    [us,{...hk,closed_trades:0}],[us,{...hk,win_rate_bps:null}],[us,{...hk,win_rate_bps:10001}],
    [us,{...hk,fees_minor:null}],[us,{...hk,return_bps:null}]])
    assert.throws(() => resultRows({...result,metrics},config))
})
