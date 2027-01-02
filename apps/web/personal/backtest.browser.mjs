import assert from 'node:assert/strict'
import {fulfillState} from './state.browser.mjs'
import {isDeepStrictEqual} from 'node:util'
import {checkResult as checkReplay} from './strategy-replay.browser.mjs'

const bought = {en:'Bought','zh-CN':'已买入'}
const notTriggered = {en:'Buy not triggered','zh-CN':'未触发买入'}
const empty = ['0.00','0.00%','0.00','0.00%','0','']
const engine = {name:'bt',version:'1.4.1'}
const dependencyError = [
  'A backtest dependency is unavailable. Neither market has a result. Check the offline dependency versions. Strategy replay is separate. The desk will not switch engines or start a replay automatically.',
  '回测依赖不可用，本次两市均无回测结果。请核对离线依赖版本。策略回放是独立功能，工作台不会自动切换引擎或启动回放。',
]

// Same missing-bar case as test_missing_last_bar_preserves_terminal_mark.
function withoutLastBar(first) {
  const reply = structuredClone(first)
  for (const m of reply.metrics) {
    const us = m.route === 'US-S'
    Object.assign(m,{trades:m.trades.slice(0,1),fees_minor:100,closed_trades:0,win_rate_bps:null,
      net_minor:us ? 1880 : 8900,return_bps:us ? 19 : 89,max_drawdown_bps:null})
    m.drawdown_points[0].equity_minor = null
    m.drawdown_points[1].equity_minor = us ? 1001880 : 1008900
  }
  return reply
}

async function checkFieldError(input,message) {
  const id = (await input.getAttribute('id'))+'-error'
  const error = input.locator('..').locator('#'+id)
  assert.equal(await input.getAttribute('aria-invalid'),message ? 'true' : null)
  assert.equal(await input.getAttribute('aria-errormessage'),message ? id : null)
  if (message) {
    assert.ok(await error.isVisible())
    assert.equal(await error.textContent(),message)
  } else assert.equal(await error.count(),0)
}

function backtestPanel(page) {
  const panel = page.locator('#backtest')
  const results = panel.locator('#backtest-results')
  const fields = panel.getByRole('spinbutton')
  const submit = panel.locator('button[type=submit]')
  const copy = panel.locator('button[type=button]')
  const source = panel.locator('#confirmed-inputs')
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  const inputs = () => fields.evaluateAll(nodes => nodes.map(node => node.value))
  async function checkRows(locale,us,hk,quantities=[0,0],{missingBar=false,knownEngine=true}={}) {
    const en = locale === 'en'
    const table = panel.locator('#backtest-results > table')
    const details = results.locator('article')
    const label = results.locator('#backtest-source')
    assert.ok(await label.isVisible())
    assert.equal(await label.textContent(),
      (en ? 'Strategy trend-2-v1 · Execution engine ' : '策略 trend-2-v1 · 执行引擎 ')+
      (knownEngine ? 'bt 1.4.1' : en ? 'Unknown' : '未知'))
    if (!knownEngine) assert.doesNotMatch(await results.textContent(),/\bbt\b|1\.4\.[01]|other-engine/)
    assert.equal(await details.count(),2)
    assert.ok(await results.getByText(en ?
      'Max drawdown measures the largest percentage drop from a running peak across these three points only. It uses backtest equity, independent of the simulator account.' :
      '最大回撤仅按这三个点计算，取权益相对当时历史最高值的最大跌幅。回测权益独立于模拟账户。',{exact:true}).isVisible())
    assert.ok(await results.getByText(en ?
      'These synthetic backtest trades are separate from the simulator account. Net P&L already includes the fees shown below.' :
      '以下合成回测成交独立于模拟账户。净收益已扣除下列费用。',{exact:true}).isVisible())
    const tradeHeaders = en ? ['Side','Shares','Trade time (UTC)','Fill price per share','Fee included'] :
      ['方向','股数','成交时间（UTC）','成交价（每股）','已计费用']
    const headers = locale === 'en' ?
      ['Market','Currency','Buy outcome','Net P&L','Return','Fees','Max drawdown','Closed trades','Win rate'] :
      ['市场','币种','买入结果','净收益','收益率','费用','最大回撤','已平仓笔数','胜率']
    assert.equal(await page.locator('html').getAttribute('lang'),locale)
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
    assert.deepEqual(await table.locator('th').allTextContents(),headers)
    const rows = table.locator('tbody tr')
    assert.equal(await rows.count(),2)
    for (const [index,[market,currency,outcome,...metrics]] of [us,hk].entries()) {
      const cells = rows.nth(index).locator('td')
      assert.ok(await cells.nth(2).isVisible())
      assert.deepEqual(await cells.evaluateAll(nodes => nodes.map(node => node.dataset.label)),headers)
      assert.deepEqual(await cells.allTextContents(),[market,currency,outcome[locale],...metrics])
      const detail = details.nth(index)
      assert.ok(await detail.locator('h3').isVisible())
      assert.equal(await detail.locator('h3').textContent(),
        market+' · '+(en ? 'Equity at three points (UTC)' : '三点权益（UTC）'))
      const qty = quantities[index]
      let marks = ['10000.00','10000.00']
      if (missingBar) marks = [null,market === 'US-S' ? '10018.80' : '10089.00']
      else if (qty && market === 'US-S') marks = ['9978.80','10017.60']
      else if (qty) marks = qty === 200 ? ['9969.00','10158.00'] : ['9984.00','10078.00']
      const times = market === 'US-S' ? ['2026-03-06T14:33:00.002Z','2026-03-06T14:33:01.002Z'] :
        ['2026-01-05T05:01:00.002Z','2026-01-05T05:01:01.002Z']
      const points = detail.locator('.drawdown-points')
      assert.deepEqual(await points.locator('dt').allTextContents(),
        en ? ['Starting capital','Last closed bar','Last quote'] : ['起始资金','末根闭合线','末笔报价'])
      assert.deepEqual(await points.locator('dd:first-of-type').allTextContents(),
        ['10000.00',...marks].map(value => value === null ? '—' : value+' '+currency))
      assert.equal(await points.locator('time').count(),2)
      for (const [i,at] of times.entries()) {
        const time = points.locator('div').nth(i+1).locator('time')
        assert.ok(await time.isVisible())
        assert.equal(await time.textContent(),at)
        assert.equal(await time.getAttribute('datetime'),at)
      }
      for (const cell of await points.locator('dt,dd').all()) assert.ok(await cell.isVisible())
      if (!qty) {
        assert.equal(await detail.locator('table').count(),0)
        assert.ok(await detail.getByText(en ? 'No trades in this backtest.' : '本次回测无成交。').isVisible())
        continue
      }
      const fills = detail.locator('table')
      assert.equal(await fills.getAttribute('aria-label'),market+' · '+(en ? 'Backtest trades' : '回测成交'))
      assert.deepEqual(await fills.locator('th').allTextContents(),tradeHeaders)
      const expected = market === 'US-S' ?
        [['2026-03-06T14:32:01.002Z','101.02 USD'],['2026-03-06T14:33:01.002Z','102.98 USD']] :
        [['2026-01-05T05:00:01.002Z','10.10 HKD'],['2026-01-05T05:01:01.002Z','10.90 HKD']]
      const trades = fills.locator('tbody tr')
      const sides = (en ? ['Buy','Sell'] : ['买入','卖出']).slice(0,missingBar ? 1 : 2)
      assert.equal(await trades.count(),sides.length)
      for (const [i,side] of sides.entries()) {
        const values = trades.nth(i).locator('td')
        assert.deepEqual(await values.allTextContents(),[side,String(qty),...expected[i],'1.00 '+currency])
        assert.deepEqual(await values.evaluateAll(nodes => nodes.map(node => node.dataset.label)),tradeHeaders)
        for (const cell of await values.all()) assert.ok(await cell.isVisible())
      }
    }
  }
  // Each invalid edit clears a verified result until the next explicit submission.
  async function checkInvalidEdit(index,raw,valid) {
    const input = fields.nth(index)
    const locale = await page.locator('html').getAttribute('lang')
    const traffic = () => page.evaluate(() => {
      const {fetches,reads,extra} = window.navReads
      return {otherFetches:fetches-reads,extraStateReads:extra}
    })
    const before = await traffic()
    assert.ok(await results.isVisible())
    assert.equal(await input.inputValue(),valid)
    await input.fill(raw)
    assert.equal(await results.count(),0)
    assert.equal(await panel.locator('#backtest-source,.drawdown-points').count(),0)
    assert.ok(await submit.isDisabled())
    await input.press('Enter')
    for (const lang of [locale === 'en' ? 'zh-CN' : 'en',locale]) {
      await language(lang)
      assert.equal(await page.locator('html').getAttribute('lang'),lang)
      assert.equal(await results.count(),0)
      assert.equal(await panel.locator('#backtest-source,.drawdown-points').count(),0)
      assert.equal(await input.inputValue(),raw)
      await checkFieldError(input,lang === 'en' ?
        'Enter a whole number in range using digits only.' : '请在允许范围内输入整数，只用数字。')
      assert.ok(await submit.isDisabled())
      assert.ok(await page.locator('button.stop').isEnabled())
      assert.deepEqual(await traffic(),before)
    }
    await input.fill(valid)
    assert.equal(await input.inputValue(),valid)
    await checkFieldError(input,null)
    assert.ok(await submit.isEnabled())
    assert.equal(await results.count(),0)
    assert.equal(await panel.locator('#backtest-source,.drawdown-points').count(),0)
    assert.deepEqual(await traffic(),before)
  }
  return {panel,results,fields,submit,copy,source,language,inputs,checkRows,checkInvalidEdit}
}

// Full HK-S EXIT. Keep the same route installed through the timed start and both sales.
function hkExitGuard(origin,stop) {
  let controls = true
  let permit, sent, failure
  const check = () => { if (failure) throw failure }
  return {
    check,
    begin() { controls = false },
    arm(config,clicked) {
      check()
      assert.ok(!controls && !permit && !sent)
      permit = {body:JSON.stringify(config),clicked}
    },
    finish(request) {
      check()
      assert.equal(sent,request)
      controls = true
    },
    async route(intercepted) {
      if (failure) return intercepted.abort()
      const request = intercepted.request()
      const url = request.url()
      const post = request.method() === 'POST'
      if (request.method() === 'GET' && (url === origin+'/api/state' ||
          (controls && ['/','/app.js','/app.css'].some(path => url === origin+path))))
        return intercepted.continue()
      if (controls && post && url === origin+'/api/control') return intercepted.continue()
      if (permit && post && url === origin+'/api/backtest' &&
          request.headers()['content-type'] === 'application/json' && request.postData() === permit.body) {
        const {clicked} = permit
        permit = null // Consume before yielding, even if a duplicate arrives during the click check.
        if (await clicked() && !failure) {
          sent = request
          return intercepted.continue()
        }
      }
      if (failure) return intercepted.abort()
      failure = new Error(sent && url === origin+'/api/backtest' ?
        'Duplicate backtest on HK-S EXIT' : 'Unexpected request on HK-S EXIT')
      try { await intercepted.abort() } finally { await stop() }
    },
  }
}

// The live page and the offline control share registration and the handoff to EXIT.
export async function installHKExitGuard(page,origin) {
  const guard = hkExitGuard(origin,() => page.close())
  await page.route('**/*',guard.route)
  return {
    check:guard.check,
    async confirm(run) {
      guard.begin()
      const response = await run(guard)
      guard.finish(response.request())
      return response
    },
  }
}

// Dispatch only through the offline page's currently installed route.
async function checkDuplicateHK(origin,response) {
  const request = response.request()
  const forwarded = [], blocked = []
  let stops = 0
  const routes = new Map()
  const page = {
    route(pattern,handler) { routes.set(pattern,handler) },
    unroute(pattern,handler) {
      if (!handler || routes.get(pattern) === handler) routes.delete(pattern)
    },
    close() { stops++; routes.clear() },
  }
  const attempt = (r,step) => {
    const handler = routes.get('**/*')
    assert.ok(handler,'Missing HK-S EXIT route for '+step)
    return handler({
      request:() => r,continue:() => forwarded.push(r),abort:() => blocked.push(r),
    })
  }
  const session = await installHKExitGuard(page,origin)
  await session.confirm(async guard => {
    guard.arm(request.postDataJSON(),() => true)
    await attempt(request,'first backtest')
    return response
  })
  assert.deepEqual(forwarded,[request])
  const start = {method:() => 'POST',url:() => origin+'/api/control',postDataJSON:() => ({action:'start'})}
  // Race the next control against the abort, before the page has closed.
  const duplicate = attempt(request,'duplicate backtest')
  assert.throws(session.check,/Duplicate backtest on HK-S EXIT/)
  await attempt(start,'queued start')
  await duplicate
  assert.throws(session.check,/Duplicate backtest on HK-S EXIT/)
  assert.deepEqual(forwarded,[request])
  assert.deepEqual(blocked,[request,start])
  assert.equal(stops,1)
}

export async function exerciseConfirmedHK(page,origin,paused,session,checkPaused) {
  const response = await session.confirm(guard => runConfirmedHK(page,origin,paused,guard,checkPaused))
  await checkDuplicateHK(origin,response)
}

async function runConfirmedHK(page,origin,paused,guard,checkPaused) {
  const {panel,results,fields,submit,copy,source,language,inputs,checkRows,checkInvalidEdit} = backtestPanel(page)
  const {route,qty,min_move_bps} = paused.config
  assert.deepEqual([paused.status,route,qty,min_move_bps],['PAUSED','HK-S',200,0])
  const config = {'US-S':{qty:1,min_move_bps:102},'HK-S':{qty,min_move_bps}}
  const expected = ['1','102',String(qty),String(min_move_bps)]
  const endpoint = origin+'/api/backtest'
  await page.evaluate(() => { window.navReads.armed = true })
  await source.filter({hasText:'HK-S'}).waitFor()
  assert.equal(await source.textContent(),'HK-S · 股数 200 · 涨幅阈值（基点） 0')
  await fields.nth(0).fill('1')
  await fields.nth(1).fill('102')
  await fields.nth(3).fill('83')
  assert.deepEqual(await inputs(),['1','102','100','83'])
  await copy.click()
  assert.deepEqual(await inputs(),expected)
  await checkPaused(0)
  guard.check()
  assert.equal(await results.count(),0)
  assert.equal(await panel.locator('[role=alert]').count(),0)
  assert.deepEqual(await inputs(),expected)

  // Before the trusted click the only non-poll fetch must be the initial configure.
  await submit.evaluate(button => button.addEventListener('click',event => {
    const stats = window.navReads
    stats.hkClicked = event.isTrusted && stats.fetches-stats.reads === 1
  },{capture:true,once:true}))
  guard.arm(config,() => page.evaluate(() => window.navReads.hkClicked).catch(() => false))
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === endpoint && r.request().method() === 'POST'),
    submit.click(),
  ])
  assert.equal(response.status(),200)
  assert.deepEqual(response.request().postDataJSON(),config)
  const body = await response.json()
  assert.equal(body.mode,'BACKTEST')
  assert.deepEqual(body.config,config)
  const knownEngine = isDeepStrictEqual(body.engine,engine)
  assert.equal(body.metrics[0].buy_outcome,'NOT_TRIGGERED')
  assert.equal(body.metrics[0].initial_minor,1000000)
  assert.deepEqual(body.metrics[0].drawdown_points,[
    {at:'2026-03-06T14:33:00.002Z',equity_minor:1000000},{at:'2026-03-06T14:33:01.002Z',equity_minor:1000000},
  ])
  assert.deepEqual(body.metrics[0].trades,[])
  assert.deepEqual(body.metrics[1],{
    strategy:'trend-2-v1',route:'HK-S',currency:'HKD',buy_outcome:'FILLED',net_minor:15800,return_bps:158,
    drawdown_points:[
      {at:'2026-01-05T05:01:00.002Z',equity_minor:996900},{at:'2026-01-05T05:01:01.002Z',equity_minor:1015800},
    ],
    initial_minor:1000000,trades:[
      {side:'BUY',qty:200,at:'2026-01-05T05:00:01.002Z',price_minor:1010,fee_minor:100},
      {side:'SELL',qty:200,at:'2026-01-05T05:01:01.002Z',price_minor:1090,fee_minor:100},
    ],
    fees_minor:200,max_drawdown_bps:31,closed_trades:1,win_rate_bps:10000,
  })
  await results.waitFor()
  for (const locale of ['zh-CN','en','zh-CN']) {
    if (await page.locator('html').getAttribute('lang') !== locale) await language(locale)
    assert.deepEqual(await inputs(),expected)
    await checkRows(locale,['US-S','USD',notTriggered,...empty],
      ['HK-S','HKD',bought,'158.00','1.58%','2.00','0.31%','1','100.00%'],[0,200],{knownEngine})
  }
  await checkInvalidEdit(3,'1e-400','0')
  await checkPaused(1)
  assert.equal(await results.count(),0)
  assert.deepEqual(await inputs(),expected)
  return response
}

// Fresh BACKTEST page with no prior replay. Only the three static assets reach the service.
export async function checkUnknownPause(page,origin,paused) {
  const {panel,results,submit,language} = backtestPanel(page)
  const assets = new Set(['/','/app.js','/app.css'].map(path => origin+path))
  const faults = [], posts = []
  let frame = {...paused,status:'RUNNING',allowed_actions:['pause','stop']}
  let expected = null
  let replayReads = 0
  page.on('pageerror',error => faults.push(error.name))
  page.on('request',r => {
    if (r.method() === 'GET' && r.url() === origin+'/api/strategy-replay') replayReads++
  })
  await page.route('**/*',route => {
    const request = route.request()
    const url = request.url()
    if (request.method() === 'GET') {
      if (assets.delete(url)) return route.continue()
      if (url === origin+'/api/state') return fulfillState(route,frame)
    }
    if (request.method() === 'POST' && expected && url === origin+expected) {
      expected = null
      posts.push(request.postDataJSON())
      if (url === origin+'/api/control') {
        frame = paused
        return route.abort('failed')
      }
      return route.fulfill({status:503,json:{error:'BACKTEST_ENGINE_UNAVAILABLE',reason:'DEPENDENCY_UNAVAILABLE'}})
    }
    faults.push(request.method()+' '+url)
    return route.abort()
  })
  await page.goto(origin)
  const state = page.locator('.state')
  const replay = page.locator('#strategy-replay')
  await replay.locator('button').waitFor()
  await page.evaluate(() => { window.navReads.armed = true })
  expected = '/api/control'
  await state.getByRole('button',{name:'暂停',exact:true}).click()
  await state.getByText('暂停 · 结果未知，请先核对状态。',{exact:true}).waitFor()
  await state.getByText('SIMULATOR / A · 已暂停',{exact:true}).waitFor()
  assert.equal(await replay.count(),0)
  assert.deepEqual(posts,[{action:'pause'}])
  expected = '/api/backtest'
  await submit.click()
  const error = panel.getByRole('alert')
  await error.waitFor()
  for (const [i,lang] of ['zh-CN','en','zh-CN'].entries()) {
    if (i) await language(lang)
    if (i === 2) {
      // Keep the guard active through a fresh scheduled read after the failure.
      const poll = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
      const response = await poll.response()
      assert.equal(response?.status(),200)
      assert.deepEqual(await response.json(),paused)
      await state.locator('.actions button:first-child:enabled').waitFor()
    }
    const en = lang === 'en'
    assert.equal(await state.locator('strong').textContent(),'SIMULATOR / A · '+(en ? 'Paused' : '已暂停'))
    assert.ok(await state.getByText(en ? 'Pause · Outcome unknown. Check the state before continuing.' :
      '暂停 · 结果未知，请先核对状态。',{exact:true}).isVisible())
    assert.equal(await replay.count(),0)
    assert.equal(await panel.getByText(/Replay saved strategy|回放已确认策略/).count(),0)
    assert.ok(await error.isVisible())
    assert.equal(await error.innerText(),dependencyError[en ? 0 : 1])
    assert.equal(await results.count(),0)
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
    const stats = await page.evaluate(() => window.navReads)
    assert.equal(stats.extra,0)
    assert.equal(stats.fetches-stats.reads,2)
  }
  await page.close()
  assert.equal(replayReads,0)
  assert.deepEqual(posts,[{action:'pause'},{'US-S':{qty:10,min_move_bps:0},'HK-S':{qty:100,min_move_bps:0}}])
  assert.deepEqual(faults,[])
}

export async function exerciseBacktest(page,origin,initial,checkPausedPoll) {
  const {panel,results,fields,submit,copy,source,language,inputs,checkRows,checkInvalidEdit} = backtestPanel(page)
  const draft = page.locator('#order-size')
  const signal = page.locator('input[name=min_move_bps]')
  let sample = null
  let failRead = false
  let submitting = false
  let interceptedReply = null
  let readingReplay = false
  const intercepted = []
  const unexpected = []
  await page.route('**/*',async route => {
    const request = route.request()
    if (request.method() === 'GET' && request.url() === origin+'/api/state') {
      if (failRead) return route.fulfill({status:503,json:{}})
      return sample ? fulfillState(route,sample) : route.continue()
    }
    if (readingReplay && request.method() === 'GET' && request.url() === origin+'/api/strategy-replay' && request.postData() === null) {
      readingReplay = false
      return route.continue()
    }
    if (submitting && request.method() === 'POST' && request.url() === origin+'/api/backtest') {
      submitting = false
      const locked = await panel.locator('fieldset:disabled').first().waitFor({timeout:2500})
        .then(() => copy.isDisabled(),() => false)
      if (!locked) unexpected.push('copy unlocked during backtest')
      if (await results.count()) unexpected.push('old rows during backtest')
      if (interceptedReply) {
        const reply = await interceptedReply
        intercepted.push(reply.status)
        return route.fulfill(reply)
      }
      return route.continue()
    }
    unexpected.push(request.method())
    return route.abort()
  })
  const checkLocal = async () => {
    assert.deepEqual(unexpected,[])
    assert.equal(await page.evaluate(() => window.navReads.extra),0)
  }
  async function checkVisibleRows(locale,us,hk) {
    await checkRows(locale,us,hk)
    assert.ok(await panel.locator('#backtest-results > table').isVisible())
  }
  async function copyOnly(en,expected,rows) {
    assert.equal(await copy.textContent(),en ? 'Use confirmed parameters' : '带入已确认参数')
    assert.equal(submitting,false)
    await checkLocal()
    if (rows) await checkVisibleRows(en ? 'en' : 'zh-CN',...rows)
    await copy.click()
    assert.equal(await results.count(),0,'Copy must clear both backtest results')
    assert.equal(await panel.locator('#backtest-source').count(),0)
    assert.deepEqual(await inputs(),expected)
    assert.equal(await panel.locator('[role=alert]').count(),0)
    await checkLocal()
  }
  await page.evaluate(() => { window.navReads.armed = true })
  await page.getByRole('button',{name:'页面导航'}).click()
  await page.getByRole('link',{name:'离线回测'}).click()
  assert.deepEqual([initial.config.route,initial.config.qty,initial.config.min_move_bps],['US-S',10,0])
  const hint = page.locator('#legacy-threshold')
  const thresholdValue = page.locator('#config-min_move_bps-converted')
  assert.equal(await hint.count(),0) // Explicit zero is already saved.
  assert.equal(await thresholdValue.textContent(),'已保存 · 0.00%')
  assert.equal(await results.count(),0)
  async function run(qty,hkQty,threshold,reply=null) {
    // Only a deliberate submit may reach the service. Hold that one request
    // until the pending state is visible, even for a very fast local reply.
    interceptedReply = reply
    submitting = true
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin+'/api/backtest'),
      submit.click(),
    ])
    assert.equal(submitting,false)
    await checkLocal()
    assert.equal(response.status(),reply?.status ?? 200)
    const config = {'US-S':{qty,min_move_bps:threshold},'HK-S':{qty:hkQty,min_move_bps:threshold}}
    assert.deepEqual(response.request().postDataJSON(),config)
    const body = await response.json()
    if (reply) assert.deepEqual(body,reply.json)
    if (response.status() === 503) return
    assert.equal(body.mode,'BACKTEST')
    assert.deepEqual(body.config,config)
    if (!reply) assert.deepEqual(body.engine,engine)
    await results.waitFor()
    return body
  }
  const first = await run(10,100,0)
  assert.deepEqual(first.metrics.map(m => m.buy_outcome),['FILLED','FILLED'])
  const ten = ['US-S','USD',bought,'17.60','0.18%','2.00','0.21%','1','100.00%']
  const hk = ['HK-S','HKD',bought,'78.00','0.78%','2.00','0.16%','1','100.00%']
  const checkDefault = (locale,knownEngine=true) => checkRows(locale,ten,hk,[10,100],{knownEngine})
  const defaultInputs = ['10','0','100','0']
  await checkDefault('zh-CN')
  await page.locator('button[lang="en"]').click()
  await checkDefault('en')
  // Keep the actual saved replay on screen during each intercepted failure and recovery.
  const replay = page.locator('#strategy-replay')
  readingReplay = true
  const [response] = await Promise.all([
    page.waitForResponse(origin+'/api/strategy-replay'),replay.locator('button').click(),
  ])
  assert.equal(response.status(),200)
  const saved = await response.json()
  assert.equal(saved.mode,'STRATEGY_REPLAY')
  assert.deepEqual(saved.config,initial.config)
  await checkReplay(replay,saved,true)
  // Only the displayed status changes. Never start or pause the service.
  const status = page.locator('.state strong')
  const nonPoll = () => page.evaluate(() => window.navReads.fetches - window.navReads.reads)
  async function checkReadLoss(expected,canSubmit,whenCleared) {
    const before = await nonPoll()
    failRead = true
    await status.filter({hasText:'状态不可用'}).waitFor()
    assert.equal(await page.locator('.desk,#backtest,#strategy-replay,input,table').count(),0)
    if (whenCleared) await whenCleared()
    assert.deepEqual(await page.locator('button.stop,.actions button:not(:first-child)')
      .evaluateAll(buttons => buttons.map(button => button.disabled)),[true,true,true])
    assert.equal(await nonPoll(),before)
    failRead = false
    await checkPausedPoll(initial)
    await panel.waitFor()
    for (const lang of ['zh-CN','en','zh-CN']) {
      if (await page.locator('html').getAttribute('lang') !== lang) await language(lang)
      assert.equal(await page.locator('html').getAttribute('lang'),lang)
      assert.deepEqual(await inputs(),expected)
      assert.equal(await submit.isEnabled(),canSubmit)
      assert.equal(await panel.locator('#backtest-results,table,article,.drawdown-points,[role=alert]').count(),0)
      assert.equal(await replay.locator('.valuation').count(),0)
      assert.ok(await page.locator('button.stop').isEnabled())
      assert.equal(await nonPoll(),before)
      await checkLocal()
    }
  }
  sample = {...initial,status:'RUNNING',allowed_actions:['pause','stop']}
  await status.filter({hasText:'SIMULATOR / A · Running'}).waitFor()
  const pauseHint = panel.locator('#backtest-pause')
  const manualPause = ['The simulation is running. Pause it manually, wait for “Paused”, then select “Run backtest”.',
    '模拟正在运行，请先手动暂停。确认状态为“已暂停”后，再点击“运行回测”。']
  const pauseUnavailable = ['Pause is unavailable. Check the simulator status. Once it shows “Paused”, select “Run backtest” manually.',
    '当前无法暂停，请核实模拟状态。确认状态为“已暂停”后，再手动点击“运行回测”。']
  const blocked = ['Backtesting is disabled while the simulation is running.','模拟运行期间无法提交回测。']
  const alert = panel.getByRole('alert')
  async function checkNoSubmission() {
    // Only the default backtest and one saved replay, plus scheduled polls.
    assert.equal(await page.evaluate(() => window.navReads.fetches - window.navReads.reads),2)
    assert.equal(await alert.count(),0)
    await checkLocal()
  }
  for (const lang of ['en','zh-CN','en']) {
    if (await page.locator('html').getAttribute('lang') !== lang) await language(lang)
    const en = lang === 'en'
    assert.equal(await status.textContent(),en ? 'SIMULATOR / A · Running' : 'SIMULATOR / A · 自动运行中')
    assert.ok(await submit.isDisabled())
    assert.equal(await submit.getAttribute('aria-describedby'),'backtest-pause')
    assert.ok(await pauseHint.isVisible())
    assert.equal(await pauseHint.textContent(),manualPause[en ? 0 : 1])
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
    assert.ok(await page.locator('button.stop').isVisible())
    assert.ok(await page.locator('button.stop').isEnabled())
    // Hit the disabled button without waiting for it to become enabled.
    const point = await submit.evaluate(button => {
      button.scrollIntoView({block:'center'})
      const rect = button.getBoundingClientRect()
      const x = rect.left + rect.width/2, y = rect.top + rect.height/2
      return {x,y,hit:document.elementFromPoint(x,y) === button}
    })
    assert.ok(point.hit)
    await page.mouse.click(point.x,point.y)
    await checkNoSubmission()
    assert.ok(await fields.first().isEditable())
    await fields.first().press('Enter')
    await checkNoSubmission()
    // A disabled default button can suppress Enter before React sees submit.
    assert.ok(await panel.locator('form').evaluate(form => {
      let submitted = false
      form.addEventListener('submit',() => { submitted = true },{once:true})
      form.requestSubmit()
      return submitted
    }))
    await checkNoSubmission()
    assert.deepEqual(await inputs(),defaultInputs)
    await checkDefault(lang)
    await checkReplay(replay,saved,en)
  }
  // A real paused poll releases the guard without sending anything itself.
  sample = null
  await checkPausedPoll(initial)
  await status.filter({hasText:'SIMULATOR / A · Paused'}).waitFor()
  assert.equal(await pauseHint.count(),0)
  assert.equal(await submit.getAttribute('aria-describedby'),null)
  assert.ok(await submit.isEnabled())
  assert.deepEqual(await inputs(),defaultInputs)
  await checkDefault('en')
  await checkNoSubmission()
  const generic = ['Backtest failed. Neither market has a result. Check the inputs and service.',
    '回测失败，两市均无结果。请检查参数与服务状态。']
  const failures = [
    [{reason:'RUNNING'},[
      'Backtest failed because the simulation was running. The page shows “Paused”. Verify the current status before retrying manually.',
      '回测失败。服务检查时模拟正在运行，页面显示“已暂停”。请核实当前状态后手动重试。']],
    [{reason:'STATUS_UNAVAILABLE'},[
      'Backtest failed. The service could not verify the simulator status. Check the status first.',
      '回测失败。服务无法确认模拟状态，请先核实状态。']],
    [{reason:'DEPENDENCY_UNAVAILABLE'},[
      dependencyError[0]+' When available, select “Replay saved strategy” to start a replay manually.',
      dependencyError[1]+' 如需回放，请在「回放已确认策略」按钮可用时手动点击。']],
    [{reason:'RECONCILIATION_FAILED'},[
      'Backtest reconciliation failed. Neither market has a verified result. Check the backtest service before retrying.',
      '回测核算未通过，两市均无可信结果。请先检查回测服务再手动重试。']],
    [{},generic],[{reason:'private-detail'},generic],[{reason:['RUNNING']},generic],
  ]
  async function checkFailure(en,expected,requests,frame=null) {
    const running = frame !== null
    assert.equal(await status.textContent(),'SIMULATOR / A · '+(running ?
      (en ? 'Running' : '自动运行中') : (en ? 'Paused' : '已暂停')))
    assert.ok(await alert.isVisible())
    assert.equal(await alert.textContent(),expected[en ? 0 : 1])
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
    assert.equal(await panel.getByText(/private-detail|BACKTEST_ENGINE_UNAVAILABLE|RUNNING|STATUS_UNAVAILABLE|DEPENDENCY_UNAVAILABLE|RECONCILIATION_FAILED/).count(),0)
    if (running) {
      const pause = page.getByRole('button',{name:en ? 'Pause' : '暂停',exact:true})
      assert.equal(await pause.isEnabled(),frame.canPause)
      assert.ok(await pauseHint.isVisible())
      assert.equal(await pauseHint.textContent(),frame.guidance[en ? 0 : 1])
    } else assert.equal(await pauseHint.count(),0)
    assert.equal(await results.count(),0)
    assert.equal(await panel.locator('p.quiet').filter({hasText:'trend-2-v1 ·'}).count(),0)
    assert.equal(await panel.locator('#backtest-source,table,article,.drawdown-points').count(),0)
    assert.equal(await panel.getByText(/Bought|已买入|101\.02 USD|10\.10 HKD/).count(),0)
    assert.deepEqual(await inputs(),defaultInputs)
    assert.equal(await submit.isEnabled(),!running)
    assert.ok(await page.locator('button.stop').isEnabled())
    assert.ok(await replay.getByRole('button',{name:en ? 'Replay saved strategy' : '回放已确认策略',exact:true}).isVisible())
    await checkReplay(replay,saved,en)
    assert.equal(await page.evaluate(() => window.navReads.fetches - window.navReads.reads),requests)
    await checkLocal()
  }
  // Vary only the optional source on existing retries, alternating with the verified response.
  const legacy = {...first}
  delete legacy.engine
  const recoveries = [
    [legacy,false],[first,true],
    [{...first,engine:{...engine,version:'1.4.0'}},false],[first,true],
    [{...first,engine:{...engine,name:'other-engine'}},false],[first,true],
    [withoutLastBar(first),true],
  ]
  assert.equal(recoveries.length,failures.length)
  for (const [i,[payload,expected]] of failures.entries()) {
    // One real backtest, one saved replay, earlier pairs and this explicit failure.
    const requests = 3 + 2*i
    await run(10,100,0,{status:503,json:{error:'BACKTEST_ENGINE_UNAVAILABLE',...payload}})
    await alert.waitFor()
    await checkFailure(true,expected,requests)
    await language('zh-CN')
    await checkFailure(false,expected,requests)
    if (payload.reason === 'RUNNING' || payload.reason === 'STATUS_UNAVAILABLE') {
      // A new RUNNING snapshot cannot reclassify a failed status check.
      const wasRunning = payload.reason === 'RUNNING'
      const rejected = wasRunning ? ['Backtest failed. The simulator was running when the service checked.',
        '回测失败。服务检查时模拟正在运行。'] : expected
      const frames = wasRunning ? [{canPause:true,guidance:manualPause},{canPause:false,guidance:pauseUnavailable}] :
        [{canPause:true,guidance:blocked}]
      for (const frame of frames) {
        sample = {...initial,status:'RUNNING',allowed_actions:frame.canPause ? ['pause','stop'] : ['stop']}
        await pauseHint.filter({hasText:frame.guidance[1]}).waitFor()
        await checkFailure(false,rejected,requests,frame)
        await language('en')
        await checkFailure(true,rejected,requests,frame)
        await language('zh-CN')
      }
      sample = null
    }
    await checkPausedPoll(initial)
    await status.filter({hasText:'SIMULATOR / A · 已暂停'}).waitFor()
    await checkFailure(false,expected,requests)
    await language('en')
    await checkFailure(true,expected,requests)
    const [json,knownEngine] = recoveries[i]
    await run(10,100,0,{status:200,json})
    assert.equal(await alert.count(),0)
    for (const locale of ['en','zh-CN','en']) {
      if (await page.locator('html').getAttribute('lang') !== locale) await language(locale)
      if (i === failures.length-1) {
        await checkRows(locale,['US-S','USD',bought,'18.80','0.19%','1.00','—','0',''],
          ['HK-S','HKD',bought,'89.00','0.89%','1.00','—','0',''],[10,100],{missingBar:true,knownEngine})
      } else await checkDefault(locale,knownEngine)
      await checkReplay(replay,saved,locale === 'en')
    }
    assert.equal(await page.evaluate(() => window.navReads.fetches - window.navReads.reads),requests+1)
  }
  assert.deepEqual(intercepted,failures.flatMap(() => [503,200]))
  await checkInvalidEdit(2,'100.000000000000001','100')
  await checkLocal()
  await fields.nth(0).fill('100')
  await fields.nth(2).fill('1100')
  assert.equal(await results.count(),0)
  const second = await run(100,1100,0)
  assert.deepEqual(second.metrics.map(m => m.buy_outcome),['CASH','DEPTH'])
  const cash = ['US-S','USD',{en:'Insufficient cash','zh-CN':'现金不足'},...empty]
  const depth = ['HK-S','HKD',{en:'Insufficient market depth','zh-CN':'深度不足'},...empty]
  await checkRows('en',cash,depth)
  await page.locator('button[lang="zh-CN"]').click()
  await checkRows('zh-CN',cash,depth)
  await page.locator('button[lang="en"]').click()
  await checkRows('en',cash,depth)
  // A different, unsaved market, lot and threshold must never become the source.
  async function editStrategy() {
    await page.locator('select[name=route]').selectOption('HK-S')
    await draft.fill('300')
    await signal.fill('77')
  }
  await editStrategy()
  await language('zh-CN')
  await checkVisibleRows('zh-CN',cash,depth)
  await checkReadLoss(['100','0','1100','0'],true)
  assert.equal(await page.locator('select[name=route]').inputValue(),'US-S')
  assert.equal(await draft.inputValue(),'10')
  assert.equal(await signal.inputValue(),'0')

  // Keep only this intercepted transport alive when the old form cancels its request.
  const beforeLate = await nonPoll()
  await page.evaluate(() => {
    const started = performance.now()
    const send = window.fetch
    window.fetch = async (url,options) => {
      if (url !== '/api/backtest') return send(url,options)
      window.fetch = send
      const trace = window.lateBacktest = {}
      const {signal} = options
      let abortMs
      window.lateAbort = () => [signal.aborted,abortMs]
      signal.addEventListener('abort',() => {
        abortMs = performance.now() - started
        trace.detached = !document.querySelector('#backtest')
      })
      const response = await send(url,{...options,signal:undefined})
      trace.status = response.status
      const read = response.json.bind(response)
      response.json = async () => {
        trace.body = await read()
        return trace.body
      }
      return response
    }
  })
  let release
  interceptedReply = new Promise(resolve => { release = resolve })
  submitting = true
  try {
    const [old] = await Promise.all([
      page.waitForRequest(r => r.method() === 'POST' && r.url() === origin+'/api/backtest'),
      submit.click(),
    ])
    assert.deepEqual(old.postDataJSON(),second.config)
    await panel.locator('fieldset:disabled').first().waitFor()
    await checkReadLoss(['100','0','1100','0'],true,async () => {
      const [aborted,ms] = await page.evaluate(() => window.lateAbort())
      assert.equal(aborted,true,'Old backtest must be cancelled before read recovery')
      assert.ok(ms >= 0 && ms < 5000,'Cancellation must precede the 5s timeout')
      // Watch through remounts, including prebuilt subtrees removed before the next poll.
      await page.locator('#app').evaluate(root => {
        const inspect = records => {
          for (const {target,addedNodes} of records) {
            const selector = target.closest('#backtest') ?
              '#backtest-results,[role=alert]' : '#backtest :is(#backtest-results,[role=alert])'
            for (const node of addedNodes)
              if (node.matches?.(selector) || node.querySelector?.(selector)) window.lateBacktest.stale = true
          }
        }
        const observer = new MutationObserver(inspect)
        observer.observe(root,{childList:true,subtree:true})
        window.stopLateObserver = () => {
          inspect(observer.takeRecords())
          observer.disconnect()
        }
      })
    })
    assert.equal(submitting,false)
    assert.deepEqual(await page.evaluate(() => window.lateBacktest),{detached:true})
  } finally {
    release({status:200,json:second})
  }
  await page.waitForFunction(() => !!window.lateBacktest.body)
  await checkPausedPoll(initial)
  assert.deepEqual(await inputs(),['100','0','1100','0'])
  assert.ok(await submit.isEnabled())
  assert.equal(await panel.locator('#backtest-results,table,article,.drawdown-points,[role=alert]').count(),0)
  assert.equal(await nonPoll(),beforeLate+1)
  await checkLocal()
  assert.deepEqual(await page.evaluate(() => {
    window.stopLateObserver()
    const trace = window.lateBacktest
    delete window.lateAbort
    delete window.stopLateObserver
    delete window.lateBacktest
    return trace
  }),{detached:true,status:200,body:second})

  await editStrategy()
  // Rebuild the table after read loss using the second response, without forwarding another POST.
  await run(100,1100,0,{status:200,json:second})
  assert.deepEqual(intercepted,[...failures.flatMap(() => [503,200]),200,200])
  assert.equal(await source.textContent(),'US-S · 股数 10 · 涨幅阈值（基点） 0')
  await copyOnly(false,['10','0','1100','0'],[cash,depth])
  assert.equal(await source.locator('strong').count(),0)
  await language('en')
  assert.deepEqual(await inputs(),['10','0','1100','0'])
  assert.equal(await draft.inputValue(),'300')
  assert.equal(await signal.inputValue(),'77')
  assert.equal(await page.locator('select[name=route]').inputValue(),'HK-S')
  await fields.nth(2).fill('100')
  await fields.nth(1).fill('102')
  assert.equal(await results.count(),0)
  await fields.nth(3).fill('102')
  const third = await run(10,100,102)
  assert.deepEqual(third.metrics.map(m => m.buy_outcome),['NOT_TRIGGERED','NOT_TRIGGERED'])
  const usIdle = ['US-S','USD',notTriggered,...empty]
  const hkIdle = ['HK-S','HKD',notTriggered,...empty]
  await checkRows('en',usIdle,hkIdle)
  await page.locator('button[lang="zh-CN"]').click()
  await checkRows('zh-CN',usIdle,hkIdle)
  // Only regular polls are intercepted below. No configure request or extra GET.
  sample = {...initial,config:{...initial.config,route:'HK-S',qty:200,min_move_bps:83}}
  await source.filter({hasText:'HK-S'}).waitFor()
  assert.deepEqual(await inputs(),['10','102','100','102'])
  await draft.fill('400')
  await signal.fill('91')
  await language('en')
  assert.equal(await source.textContent(),'HK-S · Shares 200 · Threshold (bps) 83')
  await copyOnly(true,['10','102','200','83'],[usIdle,hkIdle])
  await language('zh-CN')
  assert.deepEqual(await inputs(),['10','102','200','83'])
  await fields.nth(0).fill('1')
  assert.equal(await draft.inputValue(),'400')
  assert.equal(await signal.inputValue(),'91')
  const apply = page.getByRole('button',{name:/^(应用配置|Apply settings)$/})
  const discard = page.getByRole('button',{name:/^(放弃修改，恢复已确认配置|Discard changes and restore confirmed settings)$/})
  async function checkThreshold(en,edited) {
    assert.ok(await signal.isEditable())
    assert.equal(await signal.evaluate(node => node.labels[0].textContent),en ? 'Signal threshold (bps)' : '信号阈值（基点）')
    assert.equal(await signal.inputValue(),edited ? '102' : '0')
    assert.equal(await signal.getAttribute('aria-invalid'),null)
    assert.equal(await signal.getAttribute('aria-errormessage'),null)
    assert.equal(await signal.getAttribute('aria-describedby'),(edited ? '' : 'legacy-threshold ')+'config-min_move_bps-converted')
    assert.equal(await thresholdValue.textContent(),edited ?
      (en ? 'Draft · 1.02%' : '草稿 · 1.02%') :
      (en ? 'Legacy default · 0.00%' : '旧库默认值 · 0.00%'))
    assert.ok(await thresholdValue.isVisible())
    assert.equal(await hint.count(),edited ? 0 : 1)
    const message = en ? 'Threshold missing in older settings. Using the default of 0 bps.' : '旧配置缺少涨幅阈值，使用默认值 0 基点。'
    if (!edited) {
      assert.ok(await hint.isVisible())
      assert.equal(await hint.textContent(),message)
    }
    assert.ok((await source.locator('strong').textContent()).includes(message))
    assert.equal(await apply.isEnabled(),edited)
    assert.equal(await discard.isEnabled(),edited)
    assert.equal(await page.locator('.actions .primary').isEnabled(),!edited)
    await checkLocal()
  }
  for (const route of ['HK-S','US-S']) {
    sample = structuredClone(route === 'HK-S' ? sample : initial)
    delete sample.config.min_move_bps
    await source.filter({hasText:route}).locator('strong').waitFor()
    assert.equal(await page.locator('select[name=route]').inputValue(),route)
    await checkThreshold(false,false)
    await language('en')
    await checkThreshold(true,false)
    if (route === 'HK-S') {
      assert.deepEqual(await inputs(),['1','102','200','83'])
      await copyOnly(true,['1','102','200','0'])
    }
    await signal.fill('102')
    await checkThreshold(true,true)
    await language('zh-CN')
    await checkThreshold(false,true)
    await discard.click()
    await checkThreshold(false,false)
  }
  await language('en')
  sample = {...initial,status:'REVIEW',allowed_actions:[]}
  await page.locator('.state strong').filter({hasText:'Reconciliation required'}).waitFor()
  assert.equal(await source.textContent(),'Waiting for verified settings')
  assert.ok(await copy.isDisabled())
  await language('zh-CN')
  assert.equal(await source.textContent(),'等待核实配置')
  assert.ok(await copy.isDisabled())
  assert.deepEqual(await inputs(),['1','102','200','0'])
  sample = null
  await source.filter({hasText:'US-S'}).waitFor()
  assert.deepEqual(await inputs(),['1','102','200','0'])
  // Keep the unfinished edit and US inputs, but drop the copied HK quantity.
  await fields.nth(3).fill('10001')
  await checkReadLoss(['1','102','100','10001'],false)
  await checkFieldError(fields.nth(3),'请输入 0 至 10000 基点。')
  await fields.nth(3).fill('0')
  const hkShares = fields.nth(2)
  const usThreshold = fields.nth(1)
  const lotMessage = '请输入正整数股，港股须为 100 股的整数倍。'
  await hkShares.fill('99')
  await checkFieldError(hkShares,lotMessage)
  assert.equal(await results.count(),0)
  assert.ok(await submit.isDisabled())
  await copyOnly(false,['10','0','99','0'])
  assert.ok(await submit.isDisabled())
  await checkFieldError(hkShares,lotMessage)
  await usThreshold.fill('10001')
  for (const lang of ['en','zh-CN']) {
    await language(lang)
    assert.deepEqual(await inputs(),['10','10001','99','0'])
    await checkFieldError(hkShares,lang === 'en' ? 'Use whole shares, in lots of 100 for Hong Kong.' : lotMessage)
    await checkFieldError(usThreshold,lang === 'en' ? 'Enter 0 to 10000 basis points.' : '请输入 0 至 10000 基点。')
    await checkFieldError(fields.nth(0),null)
    await checkFieldError(fields.nth(3),null)
    assert.ok(await submit.isDisabled())
    assert.ok(await page.locator('button.stop').isEnabled())
    await checkLocal()
  }
  await usThreshold.fill('0')
  await checkFieldError(usThreshold,null)
  await checkFieldError(hkShares,lotMessage)
  assert.ok(await submit.isDisabled())
  await hkShares.fill('100')
  await checkFieldError(hkShares,null)
  assert.ok(await submit.isEnabled())
  assert.equal(await results.count(),0)
  await checkLocal()
  const usShares = fields.nth(0)
  await usShares.fill('0')
  for (const lang of ['en','zh-CN']) {
    await language(lang)
    assert.deepEqual(await inputs(),['0','0','100','0'])
    await checkFieldError(usShares,lang === 'en' ? 'Enter 1 to 999999999 shares.' : '请输入 1 至 999999999 股。')
    await checkFieldError(hkShares,null)
    assert.ok(await submit.isDisabled())
    await checkLocal()
  }
  await usShares.fill('1')
  await checkFieldError(usShares,null)
  assert.ok(await submit.isEnabled())
  assert.equal(await results.count(),0)
  await checkLocal()
}
