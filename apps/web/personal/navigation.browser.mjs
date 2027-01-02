import assert from 'node:assert/strict'
import {fulfillState} from './state.browser.mjs'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {readState} from './state.mjs'
import {checkFirstFrame} from './buy-limit.browser.mjs'

const sections = ['strategy','positions','performance','orders','events','backtest','broker-reports','option-replay','option-trial','broker-settings']
const labels = {
  'zh-CN':['策略配置','资金持仓','策略表现','订单成交','事件日志','离线回测','合成回报','期权回放','期权试算','设置'],
  en:['Strategy settings','Cash & positions','Strategy results','Orders & fills','Event log','Offline backtest','Sample reports','Option replay','Option trial','Settings'],
}
const headings = {
  'zh-CN':['策略配置','资金、持仓与行情','策略表现','订单与风控','事件日志','股票离线回测','合成券商回报 · 只读','期权事件回放 · 只读','期权买方单腿试算 · 只读','设置'],
  en:['Strategy settings','Cash, positions and quotes','Strategy results','Orders and risk checks',
    'Event log','Offline stock backtest','Synthetic broker reports · Read only','Option event replay · Read only','Single-leg option trial · Read only','Settings'],
}

// Independent display cases, not a single order history or control receipt.
const logCases = [
  ['HOLD','本帧无开仓指令','No opening order this frame'],
  ['LIMIT_EXCEEDED','已拒绝 · 超过风控限额','Rejected · Risk limit exceeded'],
  ['FILLED','买入已入账','Purchase booked'],
  ['STOP','记录手动急停','Manual emergency stop recorded'],
  ['STOP_LOSS','触发止损','Stop loss triggered'],
  ['EXIT_CONFIRMED','卖出待入账','Sale awaiting booking'],
  ['UNRESOLVED_ATTEMPT','重启后订单未决，须对账。','Order unresolved after restart. Reconciliation required.'],
  ['RECONCILED','重启对账完成','Restart reconciliation complete'],
  ['FUTURE_FILLED','未识别事件','Unrecognized event'],
  ['HOLD','本帧无开仓指令','No opening order this frame'],
]

// Only NAVIGATION_SYNTHETIC. A paused purchase with no receipt for the attempted reduction.
function pausedPurchase() {
  const at = '2026-03-09T13:30:00.000Z'
  const buy = {strategy:'demo',order_id:'nav-buy',route:'US-S',currency:'USD',at,qty:10,price_minor:1000}
  return {
    environment:'SIMULATOR',account_id:'A',live_enabled:false,allow_options:false,
    status:'PAUSED',stop_reason:null,valuation_invalid:false,exit_id:'nav-exit',
    allowed_actions:['configure','start','stop','exit'],
    config:{strategy:'demo',model:'offline',route:'US-S',qty:10,max_shares:200,
      max_order_minor:500000,stop_loss_bps:500},
    accounts:[{currency:'USD',cash_minor:989900,reserved_minor:0,shares:10,reserved_shares:0},
      {currency:'HKD',cash_minor:1000000,reserved_minor:0,shares:0,reserved_shares:0}],
    quotes:[{route:'US-S',at,price_minor:1000}],
    first_frame:{route:'US-S',at,price_minor:1000,currency:'USD',model:'offline',
      min_move_bps:101,reference_minor:990,action:'BUY'},
    orders:[{...buy,side:'BUY',status:'FILLED',reason:null}],
    fills:[{...buy,execution_id:'nav-fill',fee_minor:100}],
    // Only demo/USD has a booked fill. Other display pairs have no fees.
    metrics:[
      {strategy:'demo',currency:'USD',net_minor:-100,fees_minor:100,return_bps:-1,
        win_rate_bps:null,max_drawdown_bps:1,realized_minor:0,closed_trades:0},
      {strategy:'demo',currency:'HKD',net_minor:6800,fees_minor:0,return_bps:68,
        win_rate_bps:null,max_drawdown_bps:1,realized_minor:2850,closed_trades:0},
      {strategy:'rounded',currency:'USD',net_minor:-8,fees_minor:0,return_bps:0,
        win_rate_bps:null,max_drawdown_bps:1,realized_minor:-68,closed_trades:0},
      {strategy:'flat',currency:'HKD',net_minor:0,fees_minor:0,return_bps:0,
        win_rate_bps:0,max_drawdown_bps:1,realized_minor:0,closed_trades:1},
    ],
    logs:logCases.map(([code],i) => ({code,at:new Date(Date.UTC(2026,2,9,15,0,i,123)).toISOString()})),
  }
}

async function checkEventLog(page,en,logs) {
  const table = page.getByRole('table',{name:en ? 'Event log' : '事件日志',exact:true})
  const headers = en ? ['Code','Meaning','UTC'] : ['事件代码','事件说明','UTC']
  assert.deepEqual(await table.locator('th').allTextContents(),headers)
  const rows = await table.locator('tbody tr').evaluateAll(nodes => nodes.map(row => ({
    labels:Array.from(row.cells,cell => cell.dataset.label),
    values:Array.from(row.cells,cell => cell.textContent),
    at:row.querySelector('time')?.dateTime,
  })))
  assert.deepEqual(rows,logs.map(({code,at}) => {
    const [,zhText,enText] = logCases.find(([id]) => id === code)
    return {labels:headers,values:[code,en ? enText : zhText,at.replace('T',' ').replace('Z',' UTC')],at}
  }))
  assert.ok(await table.locator('td > span').evaluateAll(cells => cells.length > 0 && cells.every(cell => {
    const box = cell.getBoundingClientRect()
    return box.width > 0 && box.height > 0 && box.left >= 0 && box.right <= innerWidth &&
      cell.scrollWidth <= cell.clientWidth && getComputedStyle(cell).visibility === 'visible'
  })))
}

async function checkPerformance(page,en,invalid = false) {
  const table = page.getByRole('table',{name:en ? 'Strategy results' : '策略表现',exact:true})
  const rows = table.locator('tbody tr')
  const gain = en ? 'Gain' : '盈利'
  const loss = en ? 'Loss' : '亏损'
  const flat = en ? 'Flat' : '持平'
  const unknown = en ? 'Unknown' : '未知'
  const expected = [
    ['demo','USD','−1.00 '+loss,'−0.01% '+loss,'1.00','—','0.01%','0.00','0'],
    ['demo','HKD','68.00 '+gain,'0.68% '+gain,'0.00','—','0.01%','28.50','0'],
    ['rounded','USD','−0.08 '+loss,'0.00% '+flat,'0.00','—','0.01%','−0.68','0'],
    ['flat','HKD','0.00 '+flat,'0.00% '+flat,'0.00','0.00%','0.01%','0.00','1'],
  ]
  assert.equal(await rows.count(),expected.length)
  for (const [i,row] of expected.entries()) {
    if (invalid) row[2] = row[3] = row[6] = unknown
    assert.deepEqual(await rows.nth(i).locator('td').allTextContents(),row)
  }
  const markers = await table.locator('.metric-change').evaluateAll(nodes => {
    function visible(node) {
      const rect = node.getBoundingClientRect()
      const style = getComputedStyle(node)
      return rect.width > 0 && rect.height > 0 && rect.left >= 0 && rect.right <= innerWidth &&
        style.visibility === 'visible' && Number(style.opacity) > 0 &&
        !(style.color.startsWith('rgba(') && style.color.endsWith(', 0)'))
    }
    return nodes.map(node => {
      const label = node.querySelector('small')
      return [node.dataset.tone,getComputedStyle(node).color,visible(node) && (!label || visible(label))]
    })
  })
  const tones = ['loss','loss','gain','gain','loss','flat','flat','flat']
  assert.deepEqual(markers.map(([tone]) => tone),invalid ? tones.fill('unknown') : tones)
  const palette = new Map()
  for (const [tone,color,visible] of markers) {
    assert.ok(visible)
    if (palette.has(tone)) assert.equal(color,palette.get(tone))
    palette.set(tone,color)
  }
  assert.equal(new Set(palette.values()).size,palette.size)
  return palette
}

// Observe the original interval and fetch synchronously. A spare tick cannot pay for a later read.
export function observePolling() {
  const schedule = window.setInterval.bind(window)
  const send = window.fetch.bind(window)
  const stats = window.navReads = {armed:false,intervals:0,reads:0,extra:0,fetches:0}
  let inTick = false
  window.setInterval = (fn,delay,...args) => {
    if (delay !== 2000) return schedule(fn,delay,...args)
    stats.intervals++
    return schedule((...values) => {
      inTick = true
      try { return fn(...values) } finally { inTick = false }
    },delay,...args)
  }
  window.fetch = (url,options) => {
    stats.fetches++
    if (url === '/api/state') {
      stats.reads++
      if (stats.armed && !inTick) stats.extra++
      inTick = false
    }
    return send(url,options)
  }
}

export async function exerciseNavigation(page,origin,synthetic,shots) {
  const faults = []
  const writes = []
  const assets = new Set(['/','/app.css','/app.js'].map(path => origin+path))
  const sample = synthetic && pausedPurchase()
  const running = synthetic && {...sample,status:'RUNNING',allowed_actions:['pause','stop']}
  let reads = 0
  let stateReply = sample
  let allowSetup = false
  let allowStop = false
  page.on('pageerror',error => faults.push(error.name))
  await page.addInitScript(observePolling)
  await page.route('**/*',route => {
    const request = route.request()
    const url = request.url()
    if (request.method() === 'GET') {
      if (assets.delete(url)) return route.continue()
      if (url === origin+'/api/state') {
        reads++
        if (!synthetic) return route.continue()
        if (!stateReply) return route.fulfill({status:503})
        return fulfillState(route,stateReply)
      }
    }
    if (allowSetup && request.method() === 'POST' && url === origin+'/api/control') {
      allowSetup = false
      writes.push(request.postDataJSON())
      return route.fulfill({json:sample})
    }
    if (allowStop && request.method() === 'POST' && url === origin+'/api/control') {
      allowStop = false
      writes.push(request.postDataJSON())
      stateReply = null
      return route.fulfill({status:503,json:{error:'STOP_UNCONFIRMED'}})
    }
    faults.push('unexpected request')
    return route.abort()
  })
  const poll = () => page.waitForResponse(r => r.url() === origin+'/api/state')
  const [initial] = await Promise.all([poll(),page.goto(origin)])
  const data = readState(await initial.json())
  assert.equal(data.status,'PAUSED')
  if (synthetic) assert.deepEqual(data,sample)
  else {
    assert.equal(initial.status(),200)
    assert.deepEqual(data.allowed_actions,['configure','start','stop'])
    assert.equal(data.config.qty,10)
    for (const key of ['quotes','orders','fills','metrics','logs']) assert.deepEqual(data[key],[])
  }
  const stop = page.locator('button.stop')
  const menu = page.locator('.section-toggle')
  const links = page.locator('#desk-links a')
  const draft = page.locator('.desk input[name="qty"]')
  const backtest = page.locator('#backtest input').first()
  const alert = page.locator('.state [role=alert]')
  const leave = page.locator('.state #leave-running')
  const verify = page.locator('.state #verify-run')
  async function checkVerification(en,connected) {
    assert.ok(await verify.isVisible())
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
    assert.equal(await verify.textContent(),connected ?
      (en ? 'Action unverified. The simulation may still be running. Check the latest status.' :
        '操作回执未核实，模拟可能仍在运行。请核对最新状态。') :
      (en ? 'The simulation may still be running. Check its status when updates resume.' :
        '模拟可能仍在运行。恢复更新后，请核实当前状态。'))
  }
  async function checkRunning(en,salePending,stopFrame=null) {
    const pause = page.getByRole('button',{name:en ? 'Pause' : '暂停',exact:true})
    // Sample the actual button and its guidance together, before another poll can repaint.
    const view = await pause.evaluate(button => {
      const panel = button.closest('.state')
      const hint = panel.querySelector('#leave-running')
      const submit = document.querySelector('#backtest button[type=submit]')
      const guidance = document.querySelector('#backtest #backtest-pause')
      const box = guidance.getBoundingClientRect()
      const {fetches,reads,extra} = window.navReads
      const visible = node => {
        const box = node.getBoundingClientRect()
        return box.width > 0 && box.height > 0 && box.top >= 0 && box.bottom <= innerHeight &&
          box.left >= 0 && box.right <= innerWidth &&
          document.elementFromPoint(box.x+box.width/2,box.y+box.height/2) === node
      }
      return {status:panel.querySelector('strong').textContent,disabled:button.matches(':disabled'),
        hint:hint.textContent,text:panel.textContent,together:visible(button) && visible(hint),
        backtestDisabled:submit.matches(':disabled'),description:submit.getAttribute('aria-describedby'),
        guidance:guidance.innerText,
        rendered:box.width > 0 && box.height > 0 && getComputedStyle(guidance).visibility === 'visible',
        otherFetches:fetches-reads,extra,
        narrow:innerWidth === 320 && document.documentElement.scrollWidth <= innerWidth}
    })
    assert.ok(view.narrow && view.together)
    assert.equal(view.status,'SIMULATOR / A · '+(en ? 'Running' : '自动运行中'))
    assert.equal(view.disabled,salePending)
    const warning = en ? 'Leaving or closing this page will not pause the simulation. ' : '离开或关闭页面不会暂停模拟。'
    const available = en ? 'To pause, select Pause and wait for confirmation.' : '如需暂停，请先点“暂停”并确认回执。'
    const unavailable = en ? 'Pause is unavailable. Check the current status.' : '当前无法暂停，请核实状态。'
    assert.equal(view.hint,warning+(salePending ? unavailable : available))
    assert.doesNotMatch(view.text,salePending ? /select Pause|点“暂停”/ : /Pause is unavailable|当前无法暂停/)
    assert.ok(view.backtestDisabled)
    assert.ok(view.rendered)
    assert.equal(view.description,'backtest-pause')
    assert.equal(view.extra,0)
    assert.equal(view.otherFetches,stopFrame ? 2 : salePending ? 1 : 0)
    if (salePending) {
      assert.equal(view.guidance,en ?
        'Pause is unavailable. Check the simulator status. Once it shows “Paused”, select “Run backtest” manually.' :
        '当前无法暂停，请核实模拟状态。确认状态为“已暂停”后，再手动点击“运行回测”。')
      if (!stopFrame) await checkVerification(en,true)
      else assert.equal(await verify.count(),0)
      assert.equal(await alert.textContent(),en ? 'Sale unverified. Check orders and fills. Do not resubmit.' :
        '卖出未核实，请核对订单与成交，勿重发。')
    } else {
      assert.equal(view.guidance,en ?
        'The simulation is running. Pause it manually, wait for “Paused”, then select “Run backtest”.' :
        '模拟正在运行，请先手动暂停。确认状态为“已暂停”后，再点击“运行回测”。')
      assert.equal(await verify.count(),0)
    }
    assert.equal(await stop.isEnabled(),stopFrame ? stopFrame.allowed_actions.includes('stop') : true)
    await checkStop()
  }
  const sellQuantity = en => page.getByRole('spinbutton',{name:en ? 'Shares to sell' : '卖出股数',exact:true})
  async function checkLocked(en) {
    const input = sellQuantity(en)
    assert.ok(await input.isDisabled())
    assert.ok(await page.locator('#backtest button[type=button]').isDisabled())
    // Include the enclosing fieldset's native lock. An ARIA flag alone cannot prevent editing.
    assert.ok(await input.evaluate(node => node.matches('input:disabled')))
  }
  const press = key => page.keyboard.press(key)
  const focused = locator => locator.evaluate(node => node === document.activeElement)
  await links.first().waitFor()
  await page.locator('.actions button:first-child:enabled').waitFor()
  assert.equal(await page.locator('html').getAttribute('lang'),'zh-CN')
  assert.equal(assets.size,0)
  await page.evaluate(() => { window.navReads.armed = true })
  if (synthetic) {
    // Only natural polls change the state. No control has been submitted yet.
    await page.setViewportSize({width:320,height:900})
    stateReply = running
    await leave.waitFor()
    for (const en of [false,true]) {
      if (en) await page.locator('button[lang="en"]').click()
      await checkRunning(en,false)
    }
    stateReply = null
    await verify.waitFor()
    assert.equal(await leave.count(),0)
    assert.ok(await stop.isDisabled())
    await checkVerification(true,false)
    await page.locator('button[lang="zh-CN"]').click()
    await checkVerification(false,false)
    stateReply = sample
    await page.locator('.state strong').filter({hasText:'已暂停'}).waitFor()
    for (const lang of ['en','zh-CN']) {
      await page.locator('button[lang="'+lang+'"]').click()
      assert.equal(await page.locator('.state strong').textContent(),'SIMULATOR / A · '+(lang === 'en' ? 'Paused' : '已暂停'))
      assert.equal(await verify.count(),0)
      assert.equal(await leave.count(),0)
      assert.ok(await stop.isEnabled())
      await checkStop()
    }
    const input = sellQuantity(false)
    const ledgerWarning = page.locator('.state p[role=status]:not(#verify-run)')
    async function checkLedgerBaseline(en) {
      assert.equal(await page.locator('.show-fills[aria-pressed=true],#fills-title + .sample-controls').count(),0)
      assert.equal(await ledgerWarning.count(),0)
      assert.equal(await verify.count(),0)
      assert.equal(await alert.count(),0)
      assert.equal(await page.locator('.book dd').first().textContent(),'9899.00')
      assert.equal(await page.getByText('nav-fill',{exact:true}).count(),1)
      await checkPerformance(page,en)
      assert.ok(await sellQuantity(en).isEnabled())
      assert.ok(await stop.isEnabled())
      assert.equal(await page.evaluate(() => window.navReads.fetches - window.navReads.reads),0)
      assert.deepEqual(writes,[])
      assert.deepEqual(faults,[])
    }
    async function checkLedgerFault(en,authorized,expected) {
      assert.equal(await page.locator('.desk,.book,table,form,input').count(),0)
      assert.doesNotMatch(await page.locator('main').textContent(),/9899\.0[01]|nav-fill|nav-buy|1\.0[01]|提交模拟卖出|Submit simulated sale/)
      assert.equal(await alert.count(),0)
      assert.ok(await ledgerWarning.isVisible())
      assert.equal(await ledgerWarning.textContent(),expected)
      await checkVerification(en,false)
      assert.equal(await stop.isEnabled(),authorized)
      if (authorized) await checkStop()
      assert.deepEqual(writes,[])
      assert.deepEqual(faults,[])
    }
    async function checkMismatch(bad,zhText,enText) {
      await page.getByRole('button',{name:'查看成交 · 订单号 nav-buy',exact:true}).press('Enter')
      assert.equal(await page.locator('#fills-title + .sample-controls [role=status]').innerText(),'仅显示此订单的成交 · nav-buy')
      assert.equal(await page.getByText('nav-fill',{exact:true}).count(),1)
      await checkStop()
      // Keep the same discrepancy while revoking and restoring only stop permission.
      let en = false
      for (const authorized of [true,false,true]) {
        stateReply = authorized ? bad : {...bad,allowed_actions:bad.allowed_actions.filter(action => action !== 'stop')}
        await ledgerWarning.waitFor()
        await page.locator(authorized ? 'button.stop:enabled' : 'button.stop:disabled').waitFor()
        await checkLedgerFault(en,authorized,en ? enText : zhText)
        en = !en
        await page.locator(en ? 'button[lang="en"]' : 'button[lang="zh-CN"]').click()
        await checkLedgerFault(en,authorized,en ? enText : zhText)
      }
      stateReply = sample
      await sellQuantity(true).waitFor()
      await checkLedgerBaseline(true)
      await page.locator('button[lang="zh-CN"]').click()
      await checkLedgerBaseline(false)
    }
    await checkLedgerBaseline(false)
    await page.getByRole('button',{name:'查看成交 · 订单号 nav-buy',exact:true}).click()
    await page.getByRole('button',{name:'清除选择，显示全部成交',exact:true}).click()
    await checkLedgerBaseline(false)
    assert.equal(await page.evaluate(() => window.navReads.extra),0)
    const badFees = structuredClone(sample)
    assert.equal(badFees.fills[0].fee_minor,100)
    badFees.metrics[0].fees_minor = 101
    await checkMismatch(badFees,'累计费用与已入账成交不符，当前无法减仓。请刷新核实。',
      'Cumulative fees do not match booked fills. Exits unavailable. Refresh and verify.')
    const badCash = structuredClone(sample)
    const usd = badCash.accounts.find(account => account.currency === 'USD')
    assert.equal(usd.cash_minor,989900)
    usd.cash_minor = 989901
    await checkMismatch(badCash,'总现金与期初余额及已入账成交不符，当前无法减仓。请刷新核实。',
      'Total cash does not match the opening balance and booked fills. Exits unavailable. Refresh and verify.')
    assert.ok(data.allowed_actions.includes('exit'))
    await input.fill('4')
    assert.equal(await input.inputValue(),'4')
    const submit = page.getByRole('button',{name:'提交模拟卖出'})
    assert.ok(await submit.isEnabled())
    // Count at the click itself, before React submits and independent of route delivery.
    await submit.evaluate(button => button.addEventListener('click',() => {
      const stats = window.navReads
      stats.beforeSubmit = stats.fetches - stats.reads
    },{capture:true,once:true}))
    allowSetup = true
    await submit.click()
    assert.equal(await page.evaluate(() => window.navReads.beforeSubmit),0)
    await alert.waitFor()
    await checkLocked(false)
    assert.deepEqual(writes,[{action:'exit',exit_id:'nav-exit',qty:4}])
  } else {
    await draft.fill('11')
  }
  await backtest.fill('7')

  async function preserved(en) {
    assert.equal(await backtest.inputValue(),'7')
    assert.ok(await page.locator('.actions .primary').isDisabled())
    assert.ok(await stop.isEnabled())
    assert.equal(await stop.textContent(),en ? 'Emergency stop' : '紧急停止')
    const discard = page.getByRole('button',{name:en ?
      'Discard changes and restore confirmed settings' : '放弃修改，恢复已确认配置',exact:true})
    assert.equal(await discard.isDisabled(),synthetic)
    if (synthetic) {
      assert.equal(await alert.textContent(),en ? 'Sale unverified. Check orders and fills. Do not resubmit.' :
        '卖出未核实，请核对订单与成交，勿重发。')
      assert.ok(await draft.isDisabled())
      await checkLocked(en)
      assert.ok(await page.getByRole('button',{name:en ? 'Submit simulated sale' : '提交模拟卖出'}).isDisabled())
      assert.equal(await page.getByText('nav-fill',{exact:true}).count(),1)
    } else {
      assert.equal(await draft.inputValue(),'11')
      assert.equal(await page.locator('.state .quiet').textContent(),en ?
        'Apply or discard changes before starting or reducing a position.' : '请先应用或放弃配置修改，再启动或减仓。')
    }
    assert.equal(writes.length,synthetic ? 1 : 0)
    assert.deepEqual(faults,[])
  }

  async function checkStop() {
    assert.ok(await stop.evaluate(button => {
      const rect = button.getBoundingClientRect()
      return document.elementFromPoint(rect.x+rect.width/2,rect.y+rect.height/2) === button
    }))
  }
  async function returnToStop() {
    for (let i=0;i<40 && !await focused(stop);i++) await press('Shift+Tab')
    assert.ok(await focused(stop))
    await checkStop()
  }
  async function capture(lang,width,phase) {
    if (!shots) return
    const file = join(shots,['navigation',lang,width,phase].join('-')+'.png')
    writeFileSync(file,await page.screenshot(),{flag:'wx',mode:0o600})
  }
  const widths = [1280,320]
  let palette
  for (const width of widths) {
    const narrow = width === 320
    await page.setViewportSize({width,height:900})
    for (const lang of ['zh-CN','en']) {
      const en = lang === 'en'
      await page.locator('button[lang="'+lang+'"]').click()
      assert.equal(await page.locator('html').getAttribute('lang'),lang)
      assert.equal(await page.evaluate(() => localStorage.getItem('quantlab.language')),lang)
      if (synthetic) await checkVerification(en,true)
      await preserved(en)
      if (!en) await press('Tab')
      await press('Tab')
      assert.ok(await focused(stop))
      await checkStop()
      assert.equal(await menu.isVisible(),narrow)
      assert.equal(await page.locator('nav').getAttribute('aria-label'),en ? 'Page sections' : '页面导航')
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      if (narrow) {
        assert.equal(await menu.getAttribute('aria-expanded'),'false')
        assert.ok(await links.first().isHidden())
        await capture(lang,width,'closed')
        await press('Tab')
        assert.ok(await focused(menu))
        await press('Space')
        await press('Tab')
        assert.ok(await focused(links.first()))
        await press('Escape')
        assert.ok(await focused(menu))
        assert.ok(await links.first().isHidden())
        await press('Shift+Tab')
        assert.ok(await focused(stop))
      } else {
        assert.ok(await page.evaluate(() => document.querySelector('.desk-rail').getBoundingClientRect().right <=
          document.querySelector('.state').getBoundingClientRect().left))
      }
      for (const [index,id] of sections.entries()) {
        if (narrow) {
          await press('Tab')
          assert.ok(await focused(menu))
          await press('Enter')
          assert.equal(await menu.getAttribute('aria-expanded'),'true')
        }
        if (!index) {
          assert.deepEqual(await links.allTextContents(),labels[lang])
          assert.equal(await links.locator('svg[aria-hidden=true] path[d]').count(),sections.length)
          await checkStop()
          await capture(lang,width,'open')
        }
        for (let i=0;i<=index;i++) await press('Tab')
        assert.ok(await focused(links.nth(index)))
        await press('Enter')
        const target = id+'-title'
        const title = page.locator('h2#'+target)
        assert.ok(await focused(title))
        assert.equal(await title.textContent(),headings[lang][index])
        assert.ok(await title.evaluate(node => {
          const {x,y,width,height} = node.getBoundingClientRect()
          return node.contains(document.elementFromPoint(x+width/2,y+height/2))
        }))
        assert.equal(await page.locator('nav [aria-current=location]').getAttribute('aria-controls'),target)
        assert.equal(await links.first().isHidden(),narrow)
        assert.equal(page.url(),origin+'/')
        await checkStop()
        if (id === 'strategy') {
          const rule = page.getByRole('region',{name:headings[lang][index],exact:true}).locator('#opening-rule')
          assert.ok(await rule.isVisible())
          assert.equal(await rule.textContent(),en ?
            'The strategy checks for an entry only on the first quote. Changing the model, order size or signal threshold later cannot trigger an entry.' :
            '策略仅在首帧行情判定是否开仓。之后切换模型、修改每单股数或信号阈值不会重新触发开仓。')
          if (synthetic) await checkFirstFrame(page,data,'US-S',en,'FILLED',101)
        }
        if (synthetic && id === 'events') await checkEventLog(page,en,data.logs)
        await preserved(en)
        if (synthetic && id === 'performance') {
          const current = await checkPerformance(page,en)
          if (palette) assert.deepEqual(current,palette)
          else palette = current
        }
        await returnToStop()
      }
    }
  }
  const checkpoint = await poll()
  assert.deepEqual(readState(await checkpoint.json()),data)
  await preserved(true)
  if (synthetic) {
    async function cleared(en) {
      assert.equal(await page.locator('.state strong').textContent(),en ? 'State unavailable' : '状态不可用')
      await checkVerification(en,false)
      assert.equal(await leave.count(),0)
      assert.equal(await page.locator('nav,.desk,table,.book,#backtest,#broker-reports,#option-replay,#option-trial,#broker-settings,input,.metric-change,#opening-rule,#opening-decision').count(),0)
      assert.doesNotMatch(await page.locator('main').textContent(),/FUTURE_FILLED|UNRESOLVED_ATTEMPT|15:00:00\.123/)
      assert.doesNotMatch(await page.locator('main').textContent(),/nav-fill|nav-buy|9899\.00|13:30:00|rounded|68\.00|−0\.08|0\.68%/)
      assert.ok(await stop.isDisabled())
      assert.equal(await alert.textContent(),en ? 'Sale unverified. Check orders and fills. Do not resubmit.' :
        '卖出未核实，请核对订单与成交，勿重发。')
    }
    stateReply = {...sample,allowed_actions:null}
    await poll()
    await page.locator('.desk').waitFor({state:'detached'})
    await cleared(true)
    await page.locator('button[lang="zh-CN"]').click()
    await cleared(false)
    // An earlier restart succeeded. This one appends only the unresolved attempt.
    const history = [
      {code:'RECONCILED',at:'2026-03-09T15:00:00.123Z'},
      {code:'UNRESOLVED_ATTEMPT',at:'2026-03-09T15:01:00.456Z'},
    ]
    // An unspent ID rules out a lock caused only by reuse of nav-exit.
    stateReply = {...sample,exit_id:'nav-next',logs:history.slice(0,1)}
    await poll()
    await page.getByText('nav-fill',{exact:true}).waitFor()
    await checkVerification(false,true)
    assert.ok(await draft.isDisabled())
    await checkLocked(false)
    assert.ok(await stop.isEnabled())
    await checkPerformance(page,false)
    await checkEventLog(page,false,history.slice(0,1))
    stateReply = {...sample,status:'REVIEW',valuation_invalid:true,allowed_actions:[],logs:history,
      metrics:sample.metrics.map(row => ({...row,net_minor:null,return_bps:null,max_drawdown_bps:null}))}
    await poll()
    await page.locator('.metric-change[data-tone=unknown]').first().waitFor()
    async function checkRestart(review) {
      const warnings = {
        en:'Reconciliation required. Past entries cannot confirm recovery for this restart. Do not resubmit.',
        'zh-CN':'当前等待对账。历史记录不能证明本次恢复成功，请勿重发。',
      }
      // Check the poll's own render before a language change could clear a stale warning.
      const log = page.getByRole('region',{name:'事件日志',exact:true})
      assert.deepEqual(await log.locator('[role=alert]').allTextContents(),review ? [warnings['zh-CN']] : [])
      await checkEventLog(page,false,history)
      for (const width of widths) {
        await page.setViewportSize({width,height:900})
        for (const lang of ['en','zh-CN']) {
          const en = lang === 'en'
          await page.locator('button[lang="'+lang+'"]').click()
          if (review) {
            const unknown = await checkPerformance(page,en,true)
            assert.ok(![...palette.values()].includes(unknown.get('unknown')))
          }
          if (width === 320) await menu.click()
          await page.locator('a[aria-controls="events-title"]').click()
          await checkEventLog(page,en,history)
          const panel = page.getByRole('region',{name:en ? 'Event log' : '事件日志',exact:true})
          assert.deepEqual(await panel.locator('[role=alert]').allTextContents(),review ? [warnings[lang]] : [])
          if (!review) assert.doesNotMatch(await panel.textContent(),/历史记录不能证明|Past entries cannot confirm/)
          // The local warning and both code/UTC pairs must fit in the same viewport.
          assert.ok(await panel.evaluate((section,count) => {
            const items = section.querySelectorAll('[role=alert],td:first-child > span,td:last-child > span')
            return items.length === count && Array.from(items).every(node => {
              const box = node.getBoundingClientRect()
              return box.width > 0 && box.height > 0 && box.top >= 0 && box.bottom <= innerHeight &&
                box.left >= 0 && box.right <= innerWidth &&
                node.contains(document.elementFromPoint(box.x+box.width/2,box.y+box.height/2))
            })
          },review ? 5 : 4))
          assert.deepEqual(writes,[{action:'exit',exit_id:'nav-exit',qty:4}])
          assert.deepEqual(faults,[])
        }
      }
    }
    await checkRestart(true)
    stateReply = {...sample,logs:history}
    await poll()
    await page.locator('.metric-change[data-tone=loss]').first().waitFor()
    await checkRestart(false)
    await checkPerformance(page,false)
    await checkLocked(false)
    // The legacy sample still has an order, a fill and HOLD log entries.
    // None of these can supply the missing model decision.
    const opening = page.locator('#opening-decision')
    stateReply = {...sample,first_frame:null}
    await poll()
    await opening.locator('p').waitFor()
    for (const lang of ['zh-CN','en']) {
      if (lang === 'en') await page.locator('button[lang="en"]').click()
      assert.equal(await opening.locator('p').textContent(),lang === 'en' ?
        'Unknown · No first quote decision on record.' : '未知 · 暂无首帧判断记录。')
      assert.equal(await opening.locator('dl,time').count(),0)
      assert.equal(await page.getByText('nav-fill',{exact:true}).count(),1)
    }
    stateReply = sample
    await poll()
    await checkFirstFrame(page,sample,'US-S',true,'FILLED',101)
    stateReply = {...sample,first_frame:{...sample.first_frame,currency:'HKD'}}
    await poll()
    await page.locator('.desk').waitFor({state:'detached'})
    await cleared(true)
    await page.locator('button[lang="zh-CN"]').click()
    await cleared(false)
    stateReply = running
    await poll()
    await checkFirstFrame(page,sample,'US-S',false,'FILLED',101)
    await leave.waitFor()
    await checkRunning(false,true)
    await page.locator('button[lang="en"]').click()
    await checkRunning(true,true)
    await page.locator('button[lang="zh-CN"]').click()
    await checkRunning(false,true)
    // Only this click may send STOP. The earlier sale remains unresolved.
    const expected = [{action:'exit',exit_id:'nav-exit',qty:4},{action:'stop'}]
    await stop.evaluate(button => button.addEventListener('click',() => {
      const stats = window.navReads
      stats.beforeStop = stats.fetches - stats.reads
    },{capture:true,once:true}))
    allowStop = true
    const [request] = await Promise.all([
      page.waitForRequest(r => r.method() === 'POST' && r.url() === origin+'/api/control'),
      stop.click(),
    ])
    assert.equal(await page.evaluate(() => window.navReads.beforeStop),1)
    assert.deepEqual(request.postDataJSON(),expected[1])
    const response = await request.response()
    assert.equal(response?.status(),503)
    assert.deepEqual(await response.json(),{error:'STOP_UNCONFIRMED'})
    const title = page.locator('.state strong')
    const receipt = page.locator('.state p[role=status]:not(#verify-run):not(#leave-running)')
    async function checkUnknownStop(frame) {
      for (const [index,lang] of ['zh-CN','en','zh-CN'].entries()) {
        if (index) await page.locator('button[lang="'+lang+'"]').click()
        const en = lang === 'en'
        assert.equal(await page.locator('html').getAttribute('lang'),lang)
        assert.ok(await title.isVisible())
        assert.ok(await alert.isVisible())
        assert.ok(await stop.isVisible())
        assert.ok(await receipt.isVisible())
        assert.equal(await receipt.innerText(),en ?
          'Original emergency stop request · Outcome unknown' : '原急停请求 · 回执未知')
        assert.equal(await stop.textContent(),en ? 'Emergency stop' : '紧急停止')
        assert.equal(await page.locator('.actions button:disabled:not(:first-child)').count(),2)
        if (!frame) {
          // A natural poll may briefly replace the unavailable title with "Reading".
          await title.filter({hasText:en ? 'State unavailable' : '状态不可用'}).waitFor()
          await cleared(en)
        } else if (frame.status === 'RUNNING') {
          await checkRunning(en,true,frame)
        } else {
          assert.equal(await title.textContent(),'SIMULATOR / A · '+(en ? 'Manual emergency stop' : '已手动急停'))
          assert.equal(await leave.count(),0)
          assert.equal(await page.locator('#backtest-pause').count(),0)
          assert.equal(await verify.count(),0)
          assert.ok(await stop.isDisabled())
          assert.equal(await alert.textContent(),en ? 'Sale unverified. Check orders and fills. Do not resubmit.' :
            '卖出未核实，请核对订单与成交，勿重发。')
        }
        const stats = await page.evaluate(() => window.navReads)
        assert.equal(stats.extra,0)
        assert.equal(stats.fetches-stats.reads,2)
        assert.deepEqual(writes,expected)
        assert.deepEqual(faults,[])
      }
    }
    await title.filter({hasText:'状态不可用'}).waitFor()
    await checkUnknownStop(null)
    async function nextStopFrame(frame) {
      stateReply = frame
      const next = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
      const reply = await next.response()
      assert.equal(reply?.status(),frame ? 200 : 503)
      if (frame) assert.deepEqual(readState(await reply.json()),frame)
      await page.locator('.actions button:first-child:enabled').waitFor()
      await checkUnknownStop(frame)
    }
    const stopped = {...running,status:'STOPPED',stop_reason:'STOP',allowed_actions:[]}
    await nextStopFrame(running)
    await nextStopFrame({...running,allowed_actions:['pause']})
    await nextStopFrame(stopped)
    await nextStopFrame(null)
    // Keep the pagehide check meaningful by restoring a populated desk first.
    await nextStopFrame(stopped)
    await page.locator('.desk').waitFor()
    // Record starts in the same turn as pagehide, independent of network event delivery.
    const beforeHide = await page.evaluate(() => {
      const before = window.navReads.fetches
      window.dispatchEvent(new Event('pagehide'))
      return before
    })
    await cleared(false)
    assert.equal(await receipt.innerText(),'原急停请求 · 回执未知')
    assert.equal(await page.evaluate(() => window.navReads.fetches),beforeHide)
  } else {
    // Before the first quote, discard must also restore the editable market.
    const market = page.locator('select[name="route"]')
    const discard = page.getByRole('button',{name:/^(放弃修改，恢复已确认配置|Discard changes and restore confirmed settings)$/})
    const apply = page.getByRole('button',{name:/^(应用配置|Apply settings)$/})
    const hint = page.locator('#order-lot-error')
    const lotText = {
      'zh-CN':'请输入正整数股，港股须为 100 股的整数倍。',
      en:'Use whole shares, in lots of 100 for Hong Kong.',
    }
    assert.equal(data.config.route,'US-S')
    const converted = ['max_order_minor','stop_loss_bps','min_move_bps']
    async function checkConversions(lang,dirty,values) {
      const source = lang === 'en' ? (dirty ? 'Draft' : 'Saved') : (dirty ? '草稿' : '已保存')
      await page.locator('#config-stop_loss_bps').evaluate(node => node.scrollIntoView({block:'center'}))
      const shown = await page.evaluate(keys => keys.map(key => {
        const input = document.getElementById('config-'+key)
        const id = 'config-'+key+'-converted'
        const hint = document.getElementById(id)
        if (!hint) return [null,input.getAttribute('aria-describedby')]
        const rect = hint.getBoundingClientRect()
        return [hint.textContent,input.getAttribute('aria-describedby'),rect.width > 0 && rect.height > 0 &&
          rect.left >= 0 && rect.right <= innerWidth && hint.scrollWidth <= hint.clientWidth &&
          rect.top >= 0 && rect.bottom <= innerHeight && document.documentElement.scrollWidth <= innerWidth &&
          document.elementFromPoint(rect.left+rect.width/2,rect.top+rect.height/2) === hint]
      }),converted)
      assert.deepEqual(shown,values.map((value,i) => value === null ? [null,null] :
        [source+' · '+value,'config-'+converted[i]+'-converted',true]))
    }
    async function checkSize(route,qty,invalid,lang = 'en') {
      assert.equal(await page.locator('html').getAttribute('lang'),lang)
      assert.equal(await market.inputValue(),route)
      assert.equal(await draft.inputValue(),qty)
      assert.equal(await draft.getAttribute('aria-invalid'),invalid ? 'true' : null)
      assert.equal(await draft.getAttribute('aria-describedby'),invalid ? 'order-lot-error' : null)
      assert.equal(await hint.count(),invalid ? 1 : 0)
      if (invalid) {
        assert.ok(await hint.isVisible())
        assert.equal(await hint.textContent(),route === 'US-S' ?
          (lang === 'en' ? 'Enter 1 to 999999999 shares.' : '请输入 1 至 999999999 股。') : lotText[lang])
        assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      }
      const dirty = route !== data.config.route || qty !== String(data.config.qty)
      await checkConversions(lang,dirty,[route === 'US-S' ? '5000.00 USD' : '5000.00 HKD','5.00%','0.00%'])
      assert.equal(await apply.isEnabled(),dirty && !invalid)
      assert.equal(await discard.isEnabled(),dirty)
      assert.equal(await page.locator('.actions .primary').isEnabled(),!dirty)
      assert.equal(await backtest.inputValue(),'7')
      assert.deepEqual(writes,[])
      assert.deepEqual(faults,[])
    }
    await market.selectOption('HK-S')
    await checkSize('HK-S','11',true)
    await discard.click()
    for (const width of widths) {
      await page.setViewportSize({width,height:900})
      await checkSize('US-S','10',false)
      await draft.fill('0')
      for (const lang of ['zh-CN','en']) {
        await page.locator('button[lang="'+lang+'"]').click()
        await checkSize('US-S','0',true,lang)
      }
      await draft.fill('1')
      await checkSize('US-S','1',false)
      await discard.click()
      await checkSize('US-S','10',false)
      // Start each edit from the saved form. A rounded match must not retire the draft.
      for (const [i,raw] of [[0,'500000.00000000001'],[2,'1e-400']]) {
        const id = 'config-'+converted[i]
        const input = page.locator('#'+id)
        const error = page.locator('#'+id+'-error')
        const saved = String(data.config[converted[i]])
        await input.fill(raw)
        assert.ok(await apply.isDisabled())
        assert.ok(await discard.isEnabled())
        assert.ok(await page.locator('.actions .primary').isDisabled())
        await input.press('Enter')
        const next = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
        const response = await next.response()
        assert.equal(response?.status(),200)
        assert.deepEqual(readState(await response.json()).config,data.config)
        await page.locator('.actions button:first-child:enabled').waitFor()
        for (const lang of ['zh-CN','en']) {
          await page.locator('button[lang="'+lang+'"]').click()
          assert.equal(await input.inputValue(),raw)
          assert.equal(await input.getAttribute('aria-errormessage'),id+'-error')
          assert.equal(await error.textContent(),lang === 'en' ?
            'Enter a whole number in range using digits only.' : '请在允许范围内输入整数，只用数字。')
          await checkConversions(lang,true,['5000.00 USD','5.00%','0.00%'].map((v,j) => j === i ? null : v))
          assert.ok(await apply.isDisabled())
          assert.ok(await discard.isEnabled())
          assert.ok(await page.locator('.actions .primary').isDisabled())
          assert.ok(await stop.isEnabled())
          assert.deepEqual(writes,[])
          assert.deepEqual(faults,[])
        }
        if (i === 0) await discard.click()
        else await input.fill(saved)
        assert.equal(await input.inputValue(),saved)
        assert.equal(await error.count(),0)
        await checkSize('US-S','10',false)
      }
      await market.selectOption('HK-S')
      await checkSize('HK-S','10',true)
      await draft.press('Enter')
      for (const lang of ['zh-CN','en']) {
        await page.locator('button[lang="'+lang+'"]').click()
        await checkSize('HK-S','10',true,lang)
      }
      await discard.click()
      await checkSize('US-S','10',false)
      await market.selectOption('HK-S')
      await checkSize('HK-S','10',true)
      await draft.fill('100.000000000000001')
      await checkSize('HK-S','100.000000000000001',true)
      await draft.fill('100')
      await checkSize('HK-S','100',false)
      const values = ['5000.00 HKD','5.00%','1.01%']
      await page.locator('#config-min_move_bps').fill('101')
      for (const lang of ['zh-CN','en']) {
        await page.locator('button[lang="'+lang+'"]').click()
        await checkConversions(lang,true,values)
        assert.ok(await apply.isEnabled())
        assert.ok(await page.locator('.actions .primary').isDisabled())
      }
      const ranges = {
        max_order_minor:{invalid:'0',valid:'500000','zh-CN':'请输入 1 至 999999999 分（HKD）。',en:'Enter 1 to 999999999 cents (HKD).'},
        stop_loss_bps:{invalid:'0',valid:'500','zh-CN':'请输入 1 至 10000 基点。',en:'Enter 1 to 10000 basis points.'},
        min_move_bps:{invalid:'10001',valid:'101','zh-CN':'请输入 0 至 10000 基点。',en:'Enter 0 to 10000 basis points.'},
      }
      async function checkRange(key,value,message) {
        const id = 'config-'+key
        const input = page.locator('#'+id)
        const error = page.locator('#'+id+'-error')
        assert.equal(await input.inputValue(),value)
        assert.equal(await input.getAttribute('aria-invalid'),message ? 'true' : null)
        assert.equal(await input.getAttribute('aria-errormessage'),message ? id+'-error' : null)
        if (message) {
          assert.ok(await error.isVisible())
          assert.equal(await error.textContent(),message)
          assert.ok(await apply.isDisabled())
          assert.ok(await page.locator('.actions .primary').isDisabled())
        } else assert.equal(await error.count(),0)
      }
      for (const [i,key] of converted.entries()) {
        const {invalid,valid,en} = ranges[key]
        const input = page.locator('#config-'+key)
        for (const value of ['',...(i === 0 ? ['1000000000'] : []),invalid]) {
          await input.fill(value)
          await checkConversions('en',true,values.map((v,j) => j === i ? null : v))
          await checkRange(key,value,en)
        }
        await page.locator('button[lang="zh-CN"]').click()
        await checkRange(key,invalid,ranges[key]['zh-CN'])
        assert.ok(await stop.isEnabled())
        await page.locator('button[lang="en"]').click()
        await input.fill(valid)
        await checkRange(key,valid,null)
        assert.ok(await apply.isEnabled())
        await checkConversions('en',true,values)
      }
      const cap = page.locator('#config-max_order_minor')
      const threshold = page.locator('#config-min_move_bps')
      await cap.fill('0')
      await threshold.fill('10001')
      for (const lang of ['zh-CN','en']) {
        await page.locator('button[lang="'+lang+'"]').click()
        await checkRange('max_order_minor','0',ranges.max_order_minor[lang])
        await checkRange('min_move_bps','10001',ranges.min_move_bps[lang])
        await checkConversions(lang,true,[null,'5.00%',null])
      }
      await cap.fill('500000')
      await checkRange('max_order_minor','500000',null)
      await checkRange('min_move_bps','10001',ranges.min_move_bps.en)
      await threshold.fill('101')
      await checkRange('min_move_bps','101',null)
      assert.ok(await apply.isEnabled())
      await cap.fill('0')
      await threshold.fill('10001')
      await page.locator('#config-max_shares').fill('0')
      await checkRange('max_order_minor','0',ranges.max_order_minor.en)
      await checkRange('min_move_bps','10001',ranges.min_move_bps.en)
      await checkRange('max_shares','0','Enter 1 to 999999999 shares.')
      await discard.click()
      for (const key of ['max_order_minor','min_move_bps','max_shares'])
        await checkRange(key,String(data.config[key]),null)
      await checkSize('US-S','10',false)
    }
    // Wait for a new page poll after both widths, not a late response to an earlier GET.
    const request = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
    const response = await request.response()
    assert.equal(response?.status(),200)
    const final = readState(await response.json())
    assert.equal(final.status,'PAUSED')
    for (const key of ['config','orders','fills','accounts'])
      assert.deepEqual(final[key],data[key],key+' changed after navigation')
  }
  const stats = await page.evaluate(() => window.navReads)
  assert.equal(stats.intervals,1)
  assert.equal(stats.extra,0)
  if (!synthetic) assert.equal(stats.fetches,stats.reads)
  if (synthetic) {
    assert.equal(stats.fetches,stats.reads+2) // Only the intercepted sale and STOP besides polling.
    const onClose = []
    page.on('request',request => onClose.push(request.method()))
    await page.close()
    assert.deepEqual(onClose,[])
  }
  assert.equal(reads,stats.reads)
  assert.equal(writes.length,synthetic ? 2 : 0)
  assert.deepEqual(faults,[])
}
