import assert from 'node:assert/strict'
import {fulfillState} from './state.browser.mjs'
import {readState} from './state.mjs'
import {checkFirstFrame} from './buy-limit.browser.mjs'
import {observePolling} from './navigation.browser.mjs'

// Independent expected values for the two synthetic tapes. Each service case
// starts paused with settings already saved outside this read-only exercise.
function sample(route,scenario) {
  const us = route === 'US-S'
  const model = scenario === 'HOLD_ONLY' ? 'hold_only' : 'offline'
  const outcome = scenario === 'HOLD_ONLY' ? 'HOLD' : scenario
  const filled = outcome === 'FILLED'
  const minute = '2026-03-09T'+(us ? '13:30' : '05:00')
  const min_move_bps = scenario === 'HOLD' ? 102 : 101
  return {
    mode:'STRATEGY_REPLAY',
    config:{strategy:'demo',model,route,qty:us ? 10 : 200,min_move_bps,
      max_shares:200,max_order_minor:(us ? 10000 : 400000) - Number(outcome === 'REJECTED'),stop_loss_bps:500},
    first_frame:{route,at:minute+':00.000Z',currency:us ? 'USD' : 'HKD',model,
      action:outcome === 'HOLD' ? 'HOLD' : 'BUY',min_move_bps,
      price_minor:us ? 1000 : 2000,reference_minor:us ? 990 : 1980},
    outcome,reason:outcome === 'REJECTED' ? 'LIMIT_EXCEEDED' : null,
    end_reason:filled ? 'STOP_LOSS' : 'COMPLETE',end_at:minute+(filled ? ':03.000Z' : ':04.000Z'),
    end_price_minor:us ? (filled ? 950 : 940) : (filled ? 1900 : 1880),
    shares:filled ? (us ? 10 : 200) : 0,fees_minor:filled ? 100 : 0,net_minor:filled ? (us ? -600 : -20100) : 0,
  }
}

function modelText(model,en) {
  return model === 'hold_only' ? (en ? 'demo · Hold only · hold_only' : 'demo · 只观望 · hold_only') :
    (en ? 'demo · Price threshold · offline' : 'demo · 涨幅阈值 · offline')
}

export async function checkResult(panel,expected,en) {
  const {first_frame:frame,config,outcome} = expected
  const filled = outcome === 'FILLED'
  const hold = outcome === 'HOLD'
  const money = n => (n/100).toFixed(2).replace('-','−')+' '+frame.currency
  const stamp = at => at.replace('T',' ').replace('Z','')
  await panel.locator('.valuation').waitFor()
  assert.equal(await panel.getByRole('alert').count(),0)
  assert.equal(await panel.locator('h2').textContent(),en ? 'Current strategy replay · Read only' : '当前策略回放 · 只读')
  assert.deepEqual(await panel.locator('.settings dd').allTextContents(),[
    modelText(config.model,en),config.route+' · '+frame.currency,String(config.qty),String(config.min_move_bps),
    String(config.max_shares),String(config.max_order_minor),String(config.stop_loss_bps),
  ])
  const values = [
    hold ? (en ? 'Hold · HOLD' : '观望 · HOLD') : (en ? 'Buy signal · BUY' : '买入信号 · BUY'),
    hold ? (en ? 'No opening order' : '未提交开仓订单') : filled ?
      (en ? 'Filled · FILLED' : '已成交 · FILLED') : (en ? 'Rejected · REJECTED' : '已拒绝 · REJECTED'),
  ]
  if (expected.reason) values.push(en ? 'Risk limit exceeded · LIMIT_EXCEEDED' : '超过风控限额 · LIMIT_EXCEEDED')
  assert.deepEqual(await panel.locator('.valuation dd').allTextContents(),[
    ...values,money(frame.reference_minor),money(frame.price_minor),stamp(frame.at),
    expected.end_reason === 'STOP_LOSS' ? (en ? 'First stop loss, shares retained · STOP_LOSS' : '首次触发止损，保留持仓 · STOP_LOSS') :
      (en ? 'Last quote · COMPLETE' : '末帧行情 · COMPLETE'),
    stamp(expected.end_at),money(expected.end_price_minor),String(expected.shares),
    money(expected.fees_minor),money(expected.net_minor),
  ])
  assert.equal(await panel.getByText(en ? 'Replay P&L after fees' : '回放净盈亏（含费）',{exact:true}).count(),1)
}

export async function exerciseStrategyReplay(page,origin,route,outcome) {
  const expected = sample(route,outcome)
  const panel = page.locator('#strategy-replay')
  const run = panel.locator('button')
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  const faults = []
  const state = origin+'/api/state'
  const replay = origin+'/api/strategy-replay'
  let reads = 0
  let intercepted = 0
  let snapshot,reply
  page.on('pageerror',error => faults.push(error.name))
  page.on('request',r => {
    if (r.url() === replay) reads++
    if (r.method() !== 'GET' || r.postData() !== null) faults.push('not read only')
  })
  await page.addInitScript(observePolling)
  await page.route('**/*',r => {
    const req = r.request()
    const url = req.url()
    if (req.method() !== 'GET' || req.postData() !== null ||
        ![origin+'/',origin+'/app.js',origin+'/app.css',state,replay].includes(url)) {
      faults.push('unexpected request')
      return r.abort()
    }
    if (url === state && snapshot) return fulfillState(r,snapshot)
    if (url === replay && reply) {
      intercepted++
      return r.fulfill(reply)
    }
    return r.continue()
  })
  async function read(url,action) {
    const [request] = await Promise.all([page.waitForRequest(url),action?.()])
    const response = await request.response()
    assert.equal(response?.status(),200)
    return response.json()
  }
  const initial = readState(await read(state,() => page.goto(origin)))
  assert.equal(initial.status,'PAUSED')
  assert.deepEqual(initial.config,expected.config)
  assert.deepEqual([initial.quotes,initial.orders,initial.fills],[[],[],[]])
  await panel.waitFor()
  await page.evaluate(() => { window.navReads.armed = true })
  const model = page.locator('select[name="model"]')
  const unsaved = expected.config.model === 'offline' ? 'hold_only' : 'offline'
  assert.equal(await model.inputValue(),expected.config.model)
  assert.equal(await model.evaluate(node => node.multiple),false)
  await model.selectOption(unsaved)
  assert.ok(await page.getByRole('button',{name:'应用配置',exact:true}).isEnabled())
  const draft = page.locator('input[name="min_move_bps"]')
  await draft.fill(outcome === 'HOLD' ? '101' : '102')
  assert.equal(reads,0)
  assert.deepEqual(await read(replay,() => run.click()),expected)
  for (const width of [1280,320]) {
    await page.setViewportSize({width,height:900})
    for (const lang of ['zh-CN','en']) {
      await language(lang)
      await checkResult(panel,expected,lang === 'en')
      assert.deepEqual(await model.locator('option').allTextContents(),lang === 'en' ?
        ['Price threshold','Hold only'] : ['涨幅阈值','只观望'])
      assert.equal(await model.inputValue(),unsaved)
      assert.equal(await draft.inputValue(),outcome === 'HOLD' ? '101' : '102')
      assert.equal(await page.locator('#opening-decision dl,#backtest table').count(),0)
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    }
  }
  assert.deepEqual(readState(await read(state)),initial)
  assert.equal(reads,1)

  if (outcome === 'FILLED') {
    // Only this section substitutes polling and replay responses. Change
    // a risk limit alone, keeping a distinct historical HOLD throughout.
    const rejected = sample(route,'REJECTED')
    const hold = sample(route,'HOLD')
    const {at,price_minor} = hold.first_frame
    snapshot = {...initial,first_frame:hold.first_frame,quotes:[{route,at,price_minor}]}
    await checkFirstFrame(page,snapshot,route,true,'HOLD',102)
    await checkResult(panel,expected,true)
    async function change(next) {
      snapshot = {...snapshot,config:next.config}
      await panel.getByText(modelText(next.config.model,true),{exact:true}).waitFor()
      for (const [i,key] of ['qty','min_move_bps','max_shares','max_order_minor','stop_loss_bps'].entries())
        await panel.locator('.settings dd').nth(2+i).filter({hasText:new RegExp('^'+next.config[key]+'$')}).waitFor()
      assert.equal(await model.inputValue(),next.config.model)
      assert.equal(await panel.locator('.valuation,[role=alert]').count(),0)
      await checkFirstFrame(page,snapshot,route,true,'HOLD',102)
    }
    await change(rejected)
    assert.equal(reads,1)
    reply = {json:rejected}
    await run.click()
    await checkResult(panel,rejected,true)
    // Delay delivery after decoding, even if the old request is cancelled.
    async function delayReplay() {
      await page.evaluate(() => {
        const send = window.fetch
        window.fetch = async (url,options) => {
          if (url !== '/api/strategy-replay') return send(url,options)
          window.fetch = send
          const response = await send(url,options)
          const body = await response.json()
          return {status:response.status,json:() => new Promise(resolve => {
            window.releaseReplay = () => resolve(body)
          })}
        }
      })
      await run.click()
      await page.waitForFunction(() => !!window.releaseReplay)
      assert.ok(await run.isDisabled())
      assert.equal(await panel.locator('.valuation').count(),0)
    }
    async function releaseReplay() {
      await page.evaluate(async () => {
        window.releaseReplay()
        delete window.releaseReplay
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
      })
      await read(state)
    }
    await delayReplay()
    await change(expected)
    assert.equal(reads,3)
    reply = {json:expected}
    await run.click()
    await checkResult(panel,expected,true)
    await releaseReplay()
    await checkResult(panel,expected,true)
    await language('zh-CN')
    await checkFirstFrame(page,snapshot,route,false,'HOLD',102)
    await checkResult(panel,expected,false)
    async function checkUnavailable() {
      await panel.getByRole('alert').waitFor()
      assert.equal(await panel.locator('.valuation').count(),0)
      assert.equal(await panel.getByRole('alert').textContent(),'回放不可用，请核对已确认配置与服务状态。')
      await language('en')
      assert.equal(await panel.locator('.valuation').count(),0)
      assert.equal(await panel.getByRole('alert').textContent(),'Replay unavailable. Check the saved settings and service.')
    }
    async function recover(data) {
      reply = {json:data}
      await run.click()
      await checkResult(panel,data,true)
      await language('zh-CN')
      await checkResult(panel,data,false)
      await language('en')
    }
    reply = {status:503,json:{error:'STRATEGY_REPLAY_UNAVAILABLE'}}
    await run.click()
    await checkUnavailable()
    await recover(expected)

    // Start each case with a visible valid fill. For tighter limits the
    // poll and replay echo agree, so a config-only comparison would pass.
    const qty = route === 'US-S' ? 1000 : 500
    const feeRoom = {config:{...expected.config,qty,max_shares:qty,max_order_minor:1_000_000},
      shares:qty,net_minor:-50100}
    for (const patch of [
      {config:rejected.config},{config:{...expected.config,max_shares:expected.shares-1}},
      feeRoom,
      {net_minor:0},{fees_minor:101},{end_reason:'COMPLETE'},
      {end_at:hold.end_at},{end_price_minor:hold.end_price_minor},
    ]) {
      if (patch.config) await change(patch)
      await language('zh-CN')
      reply = {json:{...expected,...patch}}
      assert.deepEqual(await read(replay,() => run.click()),reply.json)
      await checkUnavailable()
      // Same saved settings must still allow the genuine LIMIT_EXCEEDED result.
      if (patch === feeRoom) await recover({...rejected,config:feeRoom.config})
      if (patch.config) await change(expected)
      await recover(expected)
    }
    // A model-only change clears a visible fill. Repeat with a decoded
    // offline fill still in flight and release it after the new HOLD.
    const passive = sample(route,'HOLD_ONLY')
    assert.deepEqual(passive.config,{...expected.config,model:'hold_only'})
    await model.selectOption('hold_only')
    await checkResult(panel,expected,true)
    await page.getByRole('button',{name:'Discard changes and restore confirmed settings'}).click()
    assert.equal(await model.inputValue(),'offline')
    await checkResult(panel,expected,true)
    await change(passive)
    await recover(passive)
    await change(expected)
    reply = {json:expected}
    await delayReplay()
    await change(passive)
    await recover(passive)
    await releaseReplay()
    for (const lang of ['en','zh-CN','en']) {
      await language(lang)
      await checkResult(panel,passive,lang === 'en')
      await checkFirstFrame(page,snapshot,route,lang === 'en','HOLD',102)
    }
    await change(expected)
    await recover(expected)
    const last = {...expected,config:{...expected.config,stop_loss_bps:600},end_at:hold.end_at,
      end_price_minor:hold.end_price_minor,net_minor:route === 'US-S' ? -700 : -24100}
    for (const data of [last,{...last,config:{...last.config,stop_loss_bps:601},end_reason:'COMPLETE'}]) {
      await change(data)
      await recover(data)
    }
    snapshot = {...snapshot,live_enabled:null}
    await panel.waitFor({state:'detached'})
    snapshot = initial
    await panel.waitFor()
    assert.equal(await panel.locator('.valuation').count(),0)
  }
  assert.equal(await page.evaluate(() => window.navReads.extra),0)
  await page.close()
  // Five earlier reads, eight fault/recovery pairs, fee_room rejection, four model reads, two last ticks.
  assert.equal(intercepted,outcome === 'FILLED' ? 5 + 8*2 + 1 + 4 + 2 : 0)
  assert.equal(reads,1 + intercepted)
  assert.deepEqual(faults,[])
}
