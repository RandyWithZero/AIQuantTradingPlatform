// One authorized run against an already running, isolated personal demo.
// Synthetic cases intercept only in the test page. Never start a service or retry a control.
import assert from 'node:assert/strict'
import {fulfillState} from './state.browser.mjs'
import {createHash} from 'node:crypto'
import {mkdirSync} from 'node:fs'
import {chromium} from 'playwright-core'
import {readState} from './state.mjs'
import {checkUnknownPause,exerciseBacktest,exerciseConfirmedHK,installHKExitGuard} from './backtest.browser.mjs'
import {exerciseBinding} from './broker-binding.browser.mjs'
import {exerciseReports} from './broker-reports.browser.mjs'
import {checkFirstFrame,exerciseOpening} from './buy-limit.browser.mjs'
import {checkReopenedExit,exerciseExit} from './exit.browser.mjs'
import {exerciseNavigation,observePolling} from './navigation.browser.mjs'
import {exerciseOptionTrial} from './option-trial.browser.mjs'
import {exerciseOptionReplay} from './option-replay.browser.mjs'
import {exerciseStrategyReplay} from './strategy-replay.browser.mjs'

const [route,reason,argument] = process.argv.slice(2)
const offline = route === 'BACKTEST'
const startConflict = route === 'START_CONFLICT'
const saveConflict = route === 'SAVE_CONFLICT'
const synthetic = route === 'BROKER_REPORTS_SYNTHETIC'
const binding = route === 'BROKER_BINDING'
const reports = route === 'BROKER_REPORTS' || synthetic
const navigation = route === 'NAVIGATION' || route === 'NAVIGATION_SYNTHETIC'
const trial = route === 'OPTION_TRIAL'
const replay = route === 'US_OPTIONS' || route === 'HK_OPTIONS'
const strategy = reason === 'STRATEGY_REPLAY'
const shots = ['BROKER_REPORTS','NAVIGATION'].includes(route) && reason === '--screenshots' ? argument : null
const exiting = reason === 'EXIT'
const exitReopen = reason === 'EXIT_REOPEN'
const hkExit = exiting && route === 'HK-S'
const baseExit = hkExit && argument === '--base'
const reopen = reports || navigation || strategy || exiting ? undefined : argument
const buyLimit = reason === 'BUY_LIMIT'
const hold = reason === 'HOLD' || reason === 'HOLD_ONLY'
const delayed = reason === 'DELAYED_REOPEN'
if (shots) assert.equal(process.argv.length,5)
else if (binding) {
  if (reason === 'SYNTHETIC') assert.equal(process.argv.length,4)
  else {
    assert.equal(process.argv.length,5)
    assert.ok(['IBKR','TIGER'].includes(reason) && ['SAVE','UNLINK','EMPTY','REPLAY'].includes(argument))
  }
} else if (offline || reports || navigation || trial || replay || startConflict) assert.equal(process.argv.length,3)
else if (saveConflict) {
  assert.equal(process.argv.length,4)
  assert.ok(['POLLED','STALE'].includes(reason))
} else if (strategy) {
  assert.equal(process.argv.length,5)
  assert.ok(['US-S','HK-S'].includes(route) && ['FILLED','HOLD','HOLD_ONLY','REJECTED'].includes(argument))
} else if (exiting) {
  assert.ok(['US-S','HK-S'].includes(route))
  assert.equal(process.argv.length,baseExit ? 5 : 4,'Expected US-S EXIT or HK-S EXIT [--base]')
} else if (exitReopen) {
  assert.ok(['US-S','HK-S'].includes(route))
  assert.equal(process.argv.length,5)
  assert.match(reopen,/^[a-f0-9]{64}\.[a-f0-9]{64}$/)
} else {
  assert.ok(['US-S','HK-S'].includes(route) && ['STOP','STOP_LOSS','BUY_LIMIT','HOLD','HOLD_ONLY','DELAYED_REOPEN'].includes(reason))
  if (buyLimit || hold || delayed) assert.equal(process.argv.length,4)
  assert.ok(process.argv.length === 4 || (process.argv.length === 5 && /^[a-f0-9]{64}$/.test(reopen)))
}
assert.ok(process.env.CHROME_PATH)
if (shots) mkdirSync(shots,{mode:0o700})
const origin = 'http://127.0.0.1:8765'
const manual = reason === 'STOP'
const us = route === 'US-S'
const qty = us ? 10 : 200
const currency = us ? 'USD' : 'HKD'
const cash = us ? 989900 : 599900
const openingCashText = en => (en ? 'Outflow ' : '流出 ')+(us ? '−101.00 USD' : '−4001.00 HKD')
const tape = (us ? [1000,1020,990,950] : [2000,2040,1980,1900]).map((price_minor,i) =>
  ({route,price_minor,at:'2026-03-09T'+(us ? '13:30' : '05:00')+':0'+i+'.000Z'}))

function checkTerminal(data) {
  assert.equal(data.status,'STOPPED')
  assert.equal(data.stop_reason,reason)
  assert.equal(data.valuation_invalid,false)
  assert.deepEqual(data.allowed_actions,[])
  assert.equal(data.config.route,route)
  assert.equal(data.config.stop_loss_bps,500)
  assert.equal(data.orders.length,1)
  assert.equal(data.fills.length,1)
  const [order] = data.orders
  const [fill] = data.fills
  assert.equal(order.status,'FILLED')
  assert.equal(fill.order_id,order.order_id)
  for (const row of [order,fill])
    assert.deepEqual([row.route,row.currency,row.qty,row.price_minor,row.at],
      [route,currency,qty,tape[0].price_minor,tape[0].at])
  assert.equal(fill.fee_minor,100)
  const count = data.quotes.length
  assert.ok(manual ? count >= 1 && count < tape.length : count === tape.length)
  assert.deepEqual(data.quotes,tape.slice(0,count))
  assert.deepEqual(data.accounts.find(a => a.currency === currency),
    {currency,cash_minor:cash,reserved_minor:0,shares:qty,reserved_shares:0})
  // The one permitted difference on the first restart is the reconciliation log.
  if (reopen) assert.equal(data.logs.at(-1)?.code,'RECONCILED')
  const logs = reopen ? data.logs.slice(0,-1) : data.logs
  assert.equal(logs.at(-1)?.code,reason)
  return createHash('sha256').update(JSON.stringify({...data,logs})).digest('hex')
}

function* closingFaults(data) {
  for (const [field,from,to,error] of [
    ['realized_minor',-300,300,'pnl'],['net_minor',-300,300,'pnl'],
    ['win_rate_bps',0,10000,'trades'],['closed_trades',1,2,'trades'],
  ]) {
    const bad = structuredClone(data)
    assert.equal(bad.metrics[0][field],from)
    bad.metrics[0][field] = to
    yield {bad,error}
  }
}

function checkFlat(data) {
  assert.equal(data.status,'PAUSED')
  assert.equal(data.valuation_invalid,false)
  assert.deepEqual(data.allowed_actions,['configure','start','stop','exit'])
  assert.deepEqual([data.config.route,data.config.qty,data.config.min_move_bps],[route,qty,102])
  assert.deepEqual(data.quotes,tape.slice(0,3))
  assert.deepEqual(data.orders.map(o => [o.side,o.status,o.reason]),[
    ['BUY','FILLED',null],['SELL','REJECTED','LIMIT_EXCEEDED'],
    ['SELL','FILLED',null],['SELL','FILLED',null],
  ])
  assert.deepEqual(data.fills.map(f => [f.order_id,f.fee_minor]),
    [0,2,3].map(i => [data.orders[i].order_id,100]))
  assert.deepEqual(data.accounts,['USD','HKD'].map(code => ({
    currency:code,cash_minor:code === currency ? 999700 : 1000000,
    reserved_minor:0,shares:0,reserved_shares:0,
  })))
  assert.deepEqual(data.metrics,[{strategy:'demo',currency,net_minor:-300,fees_minor:300,
    return_bps:-3,max_drawdown_bps:us ? 3 : 71,realized_minor:-300,closed_trades:1,win_rate_bps:0}])
  for (const {bad,error} of closingFaults(data))
    assert.throws(() => readState(bad),{message:'unmatched '+error})

  // Engine._save rotates only the next decision ID on PAUSED recovery.
  // Keep every historical exit ID, including the rejection, in the book digest.
  const {exit_id,logs,...book} = data
  assert.match(exit_id,/^[a-f0-9]{32}$/)
  assert.equal(logs.filter(l => l.code === 'RECONCILED').length,exitReopen ? 1 : 0)
  if (exitReopen) assert.deepEqual(logs.at(-1),{code:'RECONCILED',at:logs.at(-1).at})
  const history = exitReopen ? logs.slice(0,-1) : logs
  assert.equal(history.at(-1)?.code,'EXIT_FILLED')
  const digest = value => createHash('sha256').update(JSON.stringify(value)).digest('hex')
  const tokenFor = (market,id) => digest([market,id])
  const token = tokenFor(route,exit_id)
  const bind = previous => digest([{...book,logs:history},previous])
  function verify(handoff,current) {
    const [saved,previous] = handoff.split('.')
    assert.equal(bind(previous),saved,'EXIT snapshot binding mismatch')
    assert.notEqual(current,previous,'EXIT ID was not rotated')
  }
  if (exitReopen) {
    verify(reopen,token)
    // Keep the actual book and simulate reuse of its old ID in both negative controls.
    const [saved,previous] = reopen.split('.')
    const foreign = tokenFor(us ? 'HK-S' : 'US-S','0123456789ab4def8123456789abcdef')
    assert.throws(() => verify(saved+'.'+foreign,previous),/EXIT snapshot binding mismatch/)
    assert.throws(() => verify(reopen,previous),/EXIT ID was not rotated/)
  }
  assert.ok(data.orders.every(o => o.exit_id !== exit_id))
  if (!exitReopen) return bind(token)+'.'+token
}

async function checkPage(page,data,en) {
  const label = manual ? (en ? 'Manual emergency stop' : '已手动急停') :
    (en ? 'Stop-loss halt' : '已止损停机')
  await page.locator('.state strong').filter({hasText:label}).waitFor()
  assert.equal(await page.locator('.state strong').textContent(),'SIMULATOR / A · '+label)
  assert.equal(await page.locator('html').getAttribute('lang'),en ? 'en' : 'zh-CN')
  await checkFirstFrame(page,data,route,en,'FILLED')
  assert.equal(await page.locator('.actions button:disabled:not(:first-child)').count(),2)
  assert.ok(await page.locator('button.stop').isDisabled())
  const book = page.locator('.book').filter({hasText:route})
  const last = data.quotes.at(-1)
  const at = last.at.replace('T',' ').replace('Z',' UTC')
  assert.deepEqual(await book.locator('dd').allTextContents(),
    [us ? '9899.00' : '5999.00','0.00',String(qty),'0',(last.price_minor/100).toFixed(2)])
  assert.equal(await book.locator('time').getAttribute('datetime'),last.at)
  assert.equal(await book.locator('small').textContent(),(en ? 'Last valuation as of ' : '末次估值截至 ')+at)
  const warning = book.locator('.position-warning')
  assert.ok(await warning.isVisible())
  assert.equal(await warning.textContent(),en ?
    'Position still open. Valuation has stopped. A stop-loss threshold does not cap losses.' :
    '尚未平仓，估值已停止。止损阈值不保证损失上限。')
  assert.equal(await page.locator('.book .position-warning').count(),1)
  const fills = page.getByRole('table',{name:en ? 'Booked fills' : '已入账成交'})
  assert.equal(await fills.locator('tbody tr').count(),1)
  assert.deepEqual((await fills.locator('td').allTextContents()).slice(0,2),
    [data.fills[0].execution_id,data.orders[0].order_id])
  assert.equal(await fills.locator('td').nth(9).textContent(),openingCashText(en))
}

// Sample the DOM on every animation callback, including while a GET is busy.
// Stop on the first gap so that later good frames cannot hide it.
function watchDelayedFrames({lang,rows,books}) {
  const trace = window.delayedFrames = {frames:0,translated:0,busy:[],idleFrame:null}
  const completedReads = () => performance.getEntriesByName(location.origin+'/api/state','resource').length
  const refresh = document.querySelector('.actions button:first-child')
  const interrupted = () => {trace.failure ??= 'Desk visibility changed'}
  document.addEventListener('visibilitychange',interrupted)
  // The desk scrolls past the viewport. Check local clipping along each
  // value's ancestor chain, without requiring all panels to fit on screen.
  const clips = new Map()
  const text = node => {
    if (!node?.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
        !node.offsetWidth || !node.offsetHeight) throw Error('Missing or hidden ledger value')
    let rect
    for (let box = node; box; box = box.parentElement) {
      if (!clips.has(box)) {
        const style = getComputedStyle(box)
        if (style.clipPath !== 'none' || style.clip !== 'auto')
          throw Error('Unexpected ledger clip on '+box.tagName)
        const x = style.overflowX !== 'visible'
        const y = style.overflowY !== 'visible'
        clips.set(box,box !== document.scrollingElement && (x || y) ?
          {x,y,bounds:box.getBoundingClientRect()} : null)
      }
      const clip = clips.get(box)
      if (!clip || box === node) continue
      rect ??= node.getBoundingClientRect()
      const {x,y,bounds} = clip
      if ((x && (rect.right <= bounds.left || rect.left >= bounds.right || !bounds.width)) ||
          (y && (rect.bottom <= bounds.top || rect.top >= bounds.bottom || !bounds.height)))
        throw Error('Ledger value outside clipping ancestor')
    }
    return node.textContent
  }
  const cells = (root,selector) => Array.from(root.querySelectorAll(selector),text)
  const same = (actual,expected) => JSON.stringify(actual) === JSON.stringify(expected)
  function checkLedger(frame) {
    clips.clear()
    const locale = document.documentElement.lang
    try {
      if (document.hidden || !refresh.isConnected) throw Error('Desk unavailable')
      for (const id of ['orders','fills']) {
        const matches = document.querySelectorAll('#'+id+'-title + table tbody tr')
        if (matches.length !== 1 || !same(cells(matches[0],'td > span'),rows[locale][id]) ||
            !text(matches[0].querySelector('time'))) throw Error(id)
      }
      const accounts = document.querySelectorAll('.book')
      if (accounts.length !== books.length) throw Error('Missing or extra account')
      for (const [i,book] of accounts.entries()) {
        const {id,code,values,times} = books[i]
        if (!text(book.querySelector('h3')).endsWith(' · '+id+' · '+code) ||
            !same(cells(book,'dd'),values) || !same(cells(book,'time'),times)) throw Error(code)
      }
      if (locale !== lang && trace.translated) throw Error('Language reverted')
      if (frame) {
        if (locale === lang) trace.translated++
        trace.frames++
      }
    } catch (error) {
      trace.failure ??= (frame ? 'Frame ' : 'Mutation before frame ')+(trace.frames+1)+': '+error.message
    }
  }
  function sample() {
    checkLedger(true)
    if (trace.failure) return
    // Close the poll in the page, even if the driver is still checking its
    // response. Count starts too, so an extra in-flight read cannot escape.
    if (!trace.round && trace.idleFrame !== null && trace.frames > trace.idleFrame) {
      const completed = completedReads()
      if (completed > trace.before) {
        const {reads,extra} = window.navReads
        trace.round = {reads,completed,extra,busy:trace.busy.slice()}
        observer.disconnect()
        window.navReads.armed = false
      }
    }
    // The ledger remains under observation throughout the final desk checks.
    trace.next = requestAnimationFrame(sample)
  }

  // React localizes side/status and rekeys the account fields by label.
  // Only the ID text nodes, their paths and the two books must stay mounted.
  const fixed = new Set()
  const ids = new Map()
  for (const cell of document.querySelectorAll(
    '#orders-title + table tbody td:first-child > span, #fills-title + table tbody td:nth-child(-n+2) > span'
  )) ids.set(cell.firstChild,cell.textContent)
  for (const node of [...ids.keys(),...document.querySelectorAll('.book')]) {
    for (let parent = node; parent; parent = parent.parentNode) fixed.add(parent)
  }
  function inspect(records) {
    // Final DOM alone misses detach/reattach or ID A -> B -> A in one batch.
    for (const record of records) {
      if (record.type === 'childList' && Array.from(record.removedNodes).some(node => fixed.has(node)))
        trace.failure ??= 'Ledger identity removed'
      if (record.type === 'characterData' && ids.has(record.target) && record.oldValue !== ids.get(record.target))
        trace.failure ??= 'Ledger ID changed'
    }
    checkLedger(false)
  }
  const ledger = new MutationObserver(inspect)
  ledger.observe(document,{subtree:true,childList:true,characterData:true,characterDataOldValue:true,
    attributeFilter:['class','style','hidden','clip-path','id','lang']})

  // Refresh tracks the serialized read's busy cycle. Identical snapshots
  // cannot show whether the controller replaced its prior data object.
  const observer = new MutationObserver(() => {
    trace.busy.push(refresh.disabled)
    if (!refresh.disabled) trace.idleFrame = trace.frames
  })
  trace.arm = minimum => {
    if (!trace.translated || refresh.disabled) return false
    // The driver count is only a lower bound. Count completed reads from
    // navigation in the same idle browser turn that attaches the observer.
    const completed = completedReads()
    if (completed < minimum || completed !== window.navReads.reads) return false
    trace.before = completed
    window.navReads.armed = true
    observer.observe(refresh,{attributeFilter:['disabled']})
    return true
  }
  trace.stop = () => {
    inspect(ledger.takeRecords())
    ledger.disconnect()
    observer.disconnect()
    cancelAnimationFrame(trace.next)
    document.removeEventListener('visibilitychange',interrupted)
    delete window.delayedFrames
    if (trace.failure) throw Error(trace.failure)
    return trace.round
  }
  trace.next = requestAnimationFrame(sample)
}

// test_opening_quote_age's 4999 ms case, reopened by the full service.
// Observe only the page's own GETs. Never resume the one-second tape.
const isStateRead = r => r.method() === 'GET' && r.url() === origin+'/api/state'

async function checkDelayedReopen(page,data,reads) {
  const first = tape[0]
  const decision = us ? '2026-03-09T13:30:04.999Z' : '2026-03-09T05:00:04.999Z'
  const intent = JSON.stringify(['SIMULATOR','A','demo',route,first.at])
  const key = createHash('sha256').update(intent).digest('hex')
  const buy = {...first,order_id:'I'+key,strategy:'demo',currency,qty}
  assert.equal(data.status,'PAUSED')
  assert.equal(data.valuation_invalid,false)
  assert.deepEqual(data.allowed_actions,['configure','start','stop','exit'])
  assert.deepEqual([data.config.route,data.config.qty,data.config.strategy],[route,qty,'demo'])
  const last = data.logs.at(-1)
  assert.equal(last?.code,'RECONCILED')
  assert.equal(data.logs.filter(l => l.code === 'RECONCILED').length,1)
  assert.deepEqual(data.quotes,[first])
  assert.deepEqual(data.orders,[{...buy,side:'BUY',exit_id:null,status:'FILLED',reason:null,decision_at:decision}])
  assert.deepEqual(data.fills,[{...buy,execution_id:'X'+key,at:decision,fee_minor:100}])
  assert.deepEqual(data.accounts,['USD','HKD'].map(code => ({
    currency:code,cash_minor:code === currency ? cash : 1000000,reserved_minor:0,
    shares:code === currency ? qty : 0,reserved_shares:0,
  })))
  assert.deepEqual(data.metrics,[{strategy:'demo',currency,net_minor:-100,fees_minor:100,
    return_bps:-1,max_drawdown_bps:1,realized_minor:0,closed_trades:0,win_rate_bps:null}])

  const [order] = data.orders
  const [fill] = data.fills
  const stamp = iso => iso.replace('T',' ').replace('Z',' UTC')
  const money = cents => (cents/100).toFixed(2)
  const rows = {}
  for (const lang of ['zh-CN','en']) {
    const en = lang === 'en'
    const side = en ? 'Buy' : '买入'
    rows[lang] = {
      orders:[order.order_id,order.strategy,order.route,order.currency,side,String(order.qty),
        money(order.price_minor),en ? 'Filled' : '已成交','—',stamp(order.at)],
      fills:[fill.execution_id,fill.order_id,fill.strategy,fill.route,fill.currency,side,String(fill.qty),
        money(fill.price_minor),money(fill.fee_minor),openingCashText(en),stamp(fill.at)],
    }
  }
  const books = data.accounts.map(a => {
    const id = a.currency === 'USD' ? 'US-S' : 'HK-S'
    const quote = data.quotes.find(q => q.route === id)
    return {id,code:a.currency,values:[money(a.cash_minor),money(a.reserved_minor),String(a.shares),
      String(a.reserved_shares),quote ? money(quote.price_minor) : '—'],times:quote ? [stamp(quote.at)] : []}
  })
  async function checkRow(name,values,at) {
    const row = page.getByRole('table',{name,exact:true}).locator('tbody tr')
    assert.equal(await row.count(),1)
    assert.ok(await row.isVisible())
    assert.deepEqual(await row.locator('td').allTextContents(),values)
    if (at) assert.equal(await row.locator('time').getAttribute('datetime'),at)
  }
  async function checkDesk(lang) {
    const en = lang === 'en'
    const loss = en ? 'Loss' : '亏损'
    assert.equal(await page.locator('html').getAttribute('lang'),lang)
    assert.deepEqual(await page.locator('.state strong').allTextContents(),
      ['SIMULATOR / A · '+(en ? 'Paused' : '已暂停')])
    await checkRow(en ? 'Orders and risk checks' : '订单与风控',rows[lang].orders,order.at)
    await checkRow(en ? 'Booked fills' : '已入账成交',rows[lang].fills,order.decision_at)
    await checkRow(en ? 'Strategy results' : '策略表现',
      ['demo',currency,'−1.00 '+loss,'−0.01% '+loss,'1.00','—','0.01%','0.00','0'])
    const events = page.getByRole('table',{name:en ? 'Event log' : '事件日志',exact:true})
    assert.deepEqual(await events.locator('tbody tr:last-child td').allTextContents(),
      [last.code,en ? 'Restart reconciliation complete' : '重启对账完成',stamp(last.at)])
    assert.equal(await page.locator('.book').count(),2)
    for (const {id,code,values} of books) {
      const book = page.locator('.book').filter({hasText:id+' · '+code})
      assert.ok(await book.isVisible())
      const quote = data.quotes.find(q => q.route === id)
      assert.deepEqual(await book.locator('dt').allTextContents(),en ?
        ['Total cash','Of which reserved','Remaining shares','Of which reserved for sale','Historical quote'] :
        ['总现金','其中预留','剩余持仓（股）','其中卖出冻结（股）','历史报价'])
      assert.deepEqual(await book.locator('dd').allTextContents(),values)
      assert.deepEqual(await book.locator('time').evaluateAll(nodes => nodes.map(n => n.dateTime)),
        quote ? [quote.at] : [])
      assert.equal(await book.locator('small').textContent(),
        (en ? 'Quote as of ' : '报价截至 ')+(quote ? stamp(quote.at) : en ? 'Unknown' : '未知'))
    }
  }

  await page.locator('.state strong').filter({hasText:'已暂停'}).waitFor()
  await checkDesk('zh-CN')
  for (const lang of ['en','zh-CN']) {
    await page.evaluate(watchDelayedFrames,{lang,rows,books})
    await page.waitForFunction(() => {
      const trace = window.delayedFrames
      if (trace.failure) throw Error(trace.failure)
      return trace.frames > 0
    })
    await page.locator('button[lang="'+lang+'"]').click()
    await checkDesk(lang)
    // Drain any pre-switch read. Only a new request and its own body qualify.
    await page.waitForFunction(minimum => {
      const trace = window.delayedFrames
      if (trace.failure) throw Error(trace.failure)
      return trace.arm(minimum)
    },reads.length)
    const before = await page.evaluate(() => window.delayedFrames.before)
    const request = reads[before] ?? await page.waitForRequest(isStateRead)
    const response = await request.response()
    assert.equal(response?.status(),200)
    assert.deepEqual(readState(await response.json()),data)
    const received = await page.evaluate(() => window.delayedFrames.frames)
    await page.waitForFunction(received => {
      const trace = window.delayedFrames
      if (trace.failure) throw Error(trace.failure)
      return !!trace.round && trace.frames > received
    },received)
    await checkDesk(lang)
    assert.deepEqual(await page.evaluate(minimum => {
      const trace = window.delayedFrames
      const round = trace.stop()
      // Any GET already seen by the driver must have a page-side start.
      // A later poll can advance both totals without changing the round.
      if (minimum > window.navReads.reads) throw Error('Untracked state GET')
      return round
    },reads.length),{reads:before+1,completed:before+1,extra:0,busy:[true,false]})
    assert.equal(reads[before],request)
  }
}

function checkSaved(before,next,config) {
  const {logs,...state} = next
  const {logs:previous,...prior} = before
  assert.deepEqual(state,{...prior,config})
  assert.deepEqual(logs.slice(0,-1),previous)
  assert.equal(logs.at(-1)?.code,'CONFIGURE')
  return next
}

// B uses the ordinary 200-only driver. A has its own context on the same service.
async function openEditor() {
  const a = await browser.newPage({viewport:{width:1280,height:900}})
  a.setDefaultTimeout(18000)
  const reads = [], writes = [], faults = []
  a.on('pageerror',error => faults.push(error.name))
  a.on('request',r => {
    if (r.method() !== 'GET') writes.push(r)
    else if (isStateRead(r)) reads.push(r)
    else if (!['/','/app.js','/app.css'].some(path => r.url() === origin+path)) faults.push(r.url())
  })
  await a.addInitScript(observePolling)
  async function checkRead(request,expected) {
    const response = await request.response()
    assert.equal(response?.status(),200)
    assert.deepEqual(readState(await response.json()),expected)
  }
  await a.goto(origin)
  await a.locator('.state strong').filter({hasText:'已暂停'}).waitFor()
  return {a,reads,writes,faults,checkRead}
}

async function checkStartConflict(b,initial,press) {
  assert.equal(initial.config.model,'offline')
  assert.deepEqual(initial.allowed_actions,['configure','start','stop'])
  const model = 'select[name="model"]'
  await b.locator(model).selectOption('hold_only')
  const held = checkSaved(initial,await press('应用配置'),{...initial.config,model:'hold_only'})
  await b.locator('.actions .primary:enabled').waitFor()
  const {a,reads,writes,faults,checkRead} = await openEditor()
  assert.equal(await a.locator(model).inputValue(),'hold_only')
  await b.locator(model).selectOption('offline') // only a draft until A's next scheduled read
  const anchor = await a.waitForRequest(isStateRead)
  await checkRead(anchor,held)
  const count = reads.indexOf(anchor)+1
  assert.ok(count > 0)
  const saved = checkSaved(held,await press('应用配置'),{...held.config,model:'offline'})

  // Check the read counter and activate the actual button in one browser task.
  // Even an in-flight poll after the anchor invalidates this one-shot window.
  const start = a.getByRole('button',{name:'自动运行',exact:true})
  const [request] = await Promise.all([
    a.waitForRequest(r => r.method() === 'POST' && r.url() === origin+'/api/control'),
    start.evaluate((button,count) => {
      const selected = document.querySelector('select[name="model"]')
      if (window.navReads.reads !== count || selected?.value !== 'hold_only' ||
          selected.selectedOptions[0].textContent !== '只观望' || !selected.getClientRects().length ||
          document.hidden || button.disabled)
        throw Error('Missed START_CONFLICT window: A read again or no longer shows the saved hold-only model')
      button.click()
    },count),
  ])
  assert.equal(reads.length,count,'Missed START_CONFLICT window: another state GET on A')
  assert.equal(writes.length,1)
  assert.equal(writes[0],request)
  assert.deepEqual(request.postDataJSON(),{action:'start',config:held.config})
  const conflict = await request.response()
  assert.equal(conflict?.status(),409)
  assert.deepEqual(await conflict.json(),{error:'CONFIG_CHANGED'})

  async function checkNotice(en) {
    const text = en ?
      'Start · Settings changed. Start was blocked. Refresh and verify the saved settings. Do not resubmit.' :
      '自动运行 · 配置已变更，未执行启动。请刷新并核实已保存的配置，勿重发。'
    await a.locator('.state').getByText(text,{exact:true}).waitFor()
    assert.equal(await a.locator('html').getAttribute('lang'),en ? 'en' : 'zh-CN')
    assert.equal(await a.getByText(en ? 'Start · Confirmed' : '自动运行 · 已确认',{exact:true}).count(),0)
    assert.equal(writes.length,1)
  }
  await checkNotice(false)
  assert.equal(await a.locator('.desk').count(),0)
  assert.ok(await start.isDisabled())
  await a.locator('button[lang="en"]').click()
  await checkNotice(true)

  await refreshEditor(a,reads,checkRead,saved)
  assert.equal(await a.locator(model).inputValue(),'offline')
  await checkNotice(true)
  await a.locator('button[lang="zh-CN"]').click()
  await checkRead(await a.waitForRequest(isStateRead),saved)
  await a.locator('.actions button:first-child:enabled').waitFor()
  assert.equal(await a.locator('.state strong').textContent(),'SIMULATOR / A · 已暂停')
  assert.equal(await a.locator(model).inputValue(),'offline')
  await checkNotice(false)
  await a.close()
  assert.equal(writes.length,1)
  assert.deepEqual(faults,[])
  return saved
}

async function refreshEditor(a,reads,checkRead,saved) {
  // Identify the explicit refresh by its page-side ordinal, not a nearby timer response.
  const index = await a.getByRole('button',{name:'Refresh',exact:true}).evaluate(button => {
    const stats = window.navReads
    const before = stats.reads
    stats.armed = true
    button.click()
    if (stats.extra !== 1 || stats.reads !== before+1) throw Error('Missing explicit refresh')
    return before
  })
  const refresh = reads[index] ?? await a.waitForRequest(isStateRead)
  assert.equal(reads[index],refresh)
  await checkRead(refresh,saved)
  await a.locator('.actions button:first-child:enabled').waitFor()
  await a.locator('.state strong').filter({hasText:'SIMULATOR / A · Paused'}).waitFor()
}

async function checkSaveConflict(b,initial,press) {
  const {a,reads,writes,faults,checkRead} = await openEditor()
  const polled = reason === 'POLLED'
  const qty = a.locator('#order-size')
  const cap = 'input[name="max_shares"]'
  const apply = a.getByRole('button',{name:/^(应用配置|Apply settings)$/})
  const control = r => r.method() === 'POST' && r.url() === origin+'/api/control'
  assert.deepEqual([initial.config.route,initial.config.qty,initial.config.max_shares],['US-S',10,200])
  assert.equal(await a.locator(cap).inputValue(),'200')
  assert.equal(await qty.inputValue(),'10')
  await qty.fill('11')
  await b.locator(cap).fill('10')
  const anchor = await a.waitForRequest(isStateRead)
  await checkRead(anchor,initial)
  const count = reads.indexOf(anchor)+1
  assert.ok(count > 0)
  assert.equal(await qty.inputValue(),'11')
  assert.ok(await apply.isEnabled())
  assert.ok(await a.locator('button.stop').isEnabled())
  const saved = checkSaved(initial,await press('应用配置'),{...initial.config,max_shares:10})
  if (polled) {
    await checkRead(await a.waitForRequest(isStateRead),saved)
  } else {
    const [request] = await Promise.all([
      a.waitForRequest(control),
      apply.evaluate((button,count) => {
        if (window.navReads.reads !== count || document.hidden || button.disabled ||
            document.querySelector('#order-size')?.value !== '11' ||
            document.querySelector('input[name="max_shares"]')?.value !== '200')
          throw Error('Missed SAVE_CONFLICT window: A read again or lost the original edit')
        button.click()
      },count),
    ])
    assert.equal(reads.length,count,'Missed SAVE_CONFLICT window: another state GET on A')
    assert.equal(writes[0],request)
    assert.deepEqual(request.postDataJSON(),{action:'configure',base_config:initial.config,
      config:{...initial.config,qty:11}})
    const response = await request.response()
    assert.equal(response?.status(),409)
    assert.deepEqual(await response.json(),{error:'CONFIG_CHANGED'})
  }
  const expectedWrites = polled ? 0 : 1
  const messages = polled ? [
    '已保存的配置发生变化，旧草稿已清除。请刷新核实后重新编辑。',
    'Saved settings changed. The old draft was cleared. Refresh and verify before editing again.',
  ] : [
    '应用配置 · 配置已变更，本次修改未保存。请刷新并核实已保存的配置，再重新编辑。',
    'Apply settings · Settings changed. Changes were not saved. Refresh, verify the saved settings and edit again.',
  ]
  async function checkNotice(en,cleared = false) {
    const panel = a.locator('.state')
    await panel.getByText(messages[Number(en)],{exact:true}).waitFor()
    assert.equal(await panel.getByText(/^(Start|自动运行) · /).count(),0)
    assert.equal(writes.length,expectedWrites)
    if (cleared) assert.equal(await a.locator('.desk').count(),0)
    else {
      assert.equal(await qty.inputValue(),'10')
      assert.equal(await a.locator(cap).inputValue(),'10')
      assert.ok(await apply.isDisabled())
      assert.ok(await a.locator('button.stop').isEnabled())
    }
  }
  await checkNotice(false,!polled)
  await a.locator('button[lang="en"]').click()
  await checkNotice(true,!polled)
  await refreshEditor(a,reads,checkRead,saved)
  await checkNotice(true)
  await a.locator('button[lang="zh-CN"]').click()
  await checkRead(await a.waitForRequest(isStateRead),saved)
  await a.locator('.actions button:first-child:enabled').waitFor()
  await checkNotice(false)

  // Only a new edit can use B's lower cap. Check the actual new request and receipt.
  await qty.fill('9')
  const [request] = await Promise.all([a.waitForRequest(control),apply.click()])
  const config = {...saved.config,qty:9}
  assert.equal(writes[expectedWrites],request)
  assert.deepEqual(request.postDataJSON(),{action:'configure',base_config:saved.config,config})
  const response = await request.response()
  assert.equal(response?.status(),200)
  const updated = checkSaved(saved,readState(await response.json()),config)
  await a.getByText('应用配置 · 已确认',{exact:true}).waitFor()
  await checkRead(await a.waitForRequest(isStateRead),updated)
  await a.close()
  assert.equal(writes.length,expectedWrites+1)
  assert.deepEqual(faults,[])
  return updated
}

async function exercise(page,hkGuard) {
  const writes = []
  const delayedReads = []
  const faults = []
  let reportReads = 0
  let replayReads = 0
  let stateReads = 0
  let hkRuns = 0
  page.setDefaultTimeout(18000)
  if (binding) return exerciseBinding(page,origin,reason,argument)
  if (strategy) return exerciseStrategyReplay(page,origin,route,argument)
  if (trial) return exerciseOptionTrial(page,origin)
  if (replay) return exerciseOptionReplay(page,origin,route.slice(0,2))
  if (navigation) return exerciseNavigation(page,origin,route === 'NAVIGATION_SYNTHETIC',shots)
  page.on('pageerror',error => faults.push(error.name))
  page.on('request',r => {
    if (delayed && isStateRead(r)) delayedReads.push(r)
    if ((offline || hkExit || exitReopen) && isStateRead(r)) stateReads++
    if ((reports || delayed || exitReopen) && r.method() !== 'GET') writes.push(r.method())
    else if (reports && r.url() === origin+'/api/broker-reports') reportReads++
    else if (offline && r.method() === 'POST' && r.url() === origin+'/api/backtest') writes.push('backtest')
    else if (offline && r.method() === 'GET' && r.url() === origin+'/api/strategy-replay' && r.postData() === null) replayReads++
    else if (hkExit && r.method() === 'POST' && r.url() === origin+'/api/backtest') hkRuns++
    else if (!offline && r.method() === 'POST' && r.url() === origin+'/api/control') writes.push(r.postDataJSON().action)
    else if (r.method() !== 'GET' || !['/','/app.js','/app.css','/api/state'].some(p => origin+p === r.url()))
      faults.push('unexpected request')
  })
  let saved
  const read = async (path,action,options) => {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin+path,options),action?.(),
    ])
    assert.equal(response.status(),200)
    const next = readState(await response.json())
    if (path === '/api/control') {
      const sent = response.request().postDataJSON()
      if (sent.action === 'start') {
        assert.deepEqual(sent,{action:'start',config:saved})
        assert.deepEqual(next.config,saved)
      } else if (sent.action === 'configure') {
        assert.deepEqual(sent,{action:'configure',base_config:saved,config:next.config})
      }
    }
    saved = next.config
    return next
  }
  const poll = (action,options) => read('/api/state',action,options)
  const press = (name,options) => {
    hkGuard?.check()
    return read('/api/control',() => page.getByRole('button',{name,exact:true}).click(options))
  }
  const until = by => {
    if (by === undefined) return undefined
    const timeout = Math.floor(by-performance.now())
    assert.ok(timeout > 0,'Missed EXIT control window')
    return {timeout}
  }
  let exerciseSynthetic
  if (synthetic) {
    const {installReportCases} = await import('./broker-reports.synthetic.mjs')
    exerciseSynthetic = await installReportCases(page,origin)
  }
  if (baseExit) await page.route('**/api/backtest*',async intercepted => {
    faults.push('unexpected backtest on HK-S EXIT --base')
    await intercepted.abort()
    await page.close()
  })
  let closingFault
  if (exitReopen) await page.route('**/*',intercepted => {
    if (closingFault && isStateRead(intercepted.request())) return fulfillState(intercepted,closingFault)
    if (intercepted.request().method() === 'GET') return intercepted.continue()
    faults.push('unexpected write on EXIT_REOPEN')
    return intercepted.abort()
  })
  if (offline || hkExit || exitReopen || delayed) await page.addInitScript(observePolling)
  let data = await poll(() => page.goto(origin))
  if (delayed) {
    await checkDelayedReopen(page,data,delayedReads)
    assert.deepEqual(writes,[])
    assert.deepEqual(faults,[])
    return
  }
  if (reports) {
    function checkTraffic(reads) {
      assert.equal(reportReads,reads)
      assert.deepEqual(writes,[])
      assert.deepEqual(faults,[])
    }
    assert.equal(data.status,'PAUSED')
    for (const key of ['orders','quotes','fills','metrics']) assert.deepEqual(data[key],[])
    checkTraffic(0)
    if (synthetic) await exerciseSynthetic(checkTraffic)
    else await exerciseReports(page,origin,shots)
    assert.deepEqual(await poll(),data)
    checkTraffic(synthetic ? 15 : 1)
    return
  }
  async function checkNextSnapshot(baseline) {
    const last = await page.waitForRequest(isStateRead)
    const response = await last.response()
    assert.equal(response?.status(),200)
    assert.deepEqual(readState(await response.json()),baseline)
  }
  async function checkPausedPoll(baseline) {
    await checkNextSnapshot(baseline)
    const stats = await page.evaluate(() => window.navReads)
    assert.equal(stats.intervals,1)
    assert.equal(stats.reads,stateReads)
    assert.equal(stats.extra,0)
  }
  if (exitReopen) {
    checkFlat(data)
    await page.locator('#opening-decision time').waitFor()
    await page.evaluate(() => { window.navReads.armed = true })
    for (const [i,lang] of ['zh-CN','en','zh-CN'].entries()) {
      if (i) await page.locator('button[lang="'+lang+'"]').click()
      await checkReopenedExit(page,data,lang)
      await checkPausedPoll(data)
      await page.locator('.actions button:first-child:enabled').waitFor()
      await checkReopenedExit(page,data,lang)
      assert.deepEqual(writes,[])
      assert.deepEqual(faults,[])
    }
    // Only after the real reopen checks. Restore from the service between faults.
    const warning = page.locator('.state p[role=status]:not(#verify-run)')
    const stop = page.locator('button.stop')
    const notices = {
      pnl:{
        en:'Closed position P&L does not match booked fills. Exits unavailable. Refresh and verify.',
        'zh-CN':'清仓盈亏与已入账成交不符，当前无法减仓。请刷新核实。',
      },
      trades:{
        en:'Closed trade count or win rate does not match booked fills. Exits unavailable. Refresh and verify.',
        'zh-CN':'完整平仓次数或胜率与已入账成交不符，当前无法减仓。请刷新核实。',
      },
    }
    for (const {bad,error} of closingFaults(data)) {
      closingFault = bad
      await warning.waitFor()
      for (const authorized of [true,false]) {
        if (!authorized) {
          closingFault = {...bad,allowed_actions:bad.allowed_actions.filter(a => a !== 'stop')}
          await page.locator('button.stop:disabled').waitFor()
        }
        for (const lang of authorized ? ['zh-CN','en'] : ['en','zh-CN']) {
          if (await page.locator('html').getAttribute('lang') !== lang)
            await page.locator('button[lang="'+lang+'"]').click()
          assert.ok(await warning.isVisible())
          assert.equal(await warning.textContent(),notices[error][lang])
          assert.equal(await page.locator('.desk,.book,table,form,input').count(),0)
          assert.equal(await stop.isEnabled(),authorized)
        }
      }
      closingFault = null
      await checkPausedPoll(data)
      await page.locator('#opening-decision time').waitFor()
      assert.equal(await warning.count(),0)
      assert.ok(await stop.isEnabled())
      await page.locator('button[lang="en"]').click()
      await checkReopenedExit(page,data,'en')
      await page.locator('button[lang="zh-CN"]').click()
      await checkReopenedExit(page,data,'zh-CN')
    }
    await page.close()
    assert.deepEqual(writes,[])
    assert.deepEqual(faults,[])
    return
  }
  if (offline) {
    assert.equal(data.status,'PAUSED')
    assert.deepEqual(data.allowed_actions,['configure','start','stop'])
    await exerciseBacktest(page,origin,data,checkPausedPoll)
    await checkPausedPoll(data)
    assert.equal(replayReads,1)
    assert.deepEqual(writes,Array(19).fill('backtest')) // Three forwarded, seven intercepted pairs and two replayed 200s.
    assert.deepEqual(faults,[])
    await page.close()
    const isolated = await browser.newPage({viewport:{width:320,height:900}})
    await isolated.addInitScript(observePolling)
    await checkUnknownPause(isolated,origin,data)
    return
  }
  if (reopen) {
    assert.equal(checkTerminal(data),reopen)
  } else {
    assert.equal(data.status,'PAUSED')
    for (const key of ['orders','quotes','fills','metrics','logs']) assert.deepEqual(data[key],[])
    assert.ok(data.accounts.every(a => a.cash_minor === 1000000 && !a.shares && !a.reserved_minor))
    if (startConflict || saveConflict) {
      const check = saveConflict ? checkSaveConflict : checkStartConflict
      const saved = await check(page,data,press)
      await checkNextSnapshot(saved)
      await page.close()
      assert.deepEqual(writes,saveConflict ? ['configure'] : ['configure','configure'])
      assert.deepEqual(faults,[])
      return
    }
    if (buyLimit || hold) {
      await exerciseOpening(page,data,press,poll,tape[0],qty,currency,reason)
      assert.deepEqual(writes,['configure','start'])
      assert.deepEqual(faults,[])
      return
    }
    const market = page.locator('fieldset select:has(option[value="HK-S"])')
    if (exiting) {
      await market.waitFor()
      assert.ok(await market.isEnabled())
      assert.equal(await page.locator('#market-lock, #stop-limit').count(),0)
      if (us) {
        await market.selectOption('HK-S')
        assert.equal(await market.inputValue(),'HK-S')
        await market.selectOption(route)
        assert.equal(await market.inputValue(),route)
      }
    }
    if (!us) {
      await market.selectOption(route)
      await page.getByRole('spinbutton',{name:/每单股数/}).fill(String(qty))
      data = await press('应用配置')
    }
    assert.deepEqual([data.config.route,data.config.qty,data.config.stop_loss_bps],[route,qty,500])
    if (baseExit) {
      assert.deepEqual([data.status,data.config.min_move_bps],['PAUSED',0])
      assert.equal(hkRuns,0)
      assert.deepEqual(writes,['configure'])
      assert.deepEqual(faults,[])
    } else if (hkExit) {
      // Sample a fresh scheduled GET after each step, outside the EXIT timing window.
      await exerciseConfirmedHK(page,origin,data,hkGuard,async expectedRuns => {
        await checkPausedPoll(data)
        assert.equal(hkRuns,expectedRuns)
        assert.deepEqual(writes,['configure'])
        assert.deepEqual(faults,[])
      })
    }
    let startBy
    if (exiting) {
      // Arm after initial load and any configuration. Time the next page GET
      // from its request event, not from the end of a possibly slow response.
      await page.locator('.actions .primary:enabled').waitFor()
      const request = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
      const anchor = performance.now()
      const response = await request.response()
      assert.equal(response?.status(),200)
      const baseline = readState(await response.json())
      assert.equal(baseline.status,'PAUSED')
      assert.deepEqual(baseline,data)
      // Polls at +2/+4 s, ticks near +3/+5 s. Never chase a missed window.
      startBy = anchor+1500
      const delay = anchor+1000-performance.now()
      if (delay > 0) await new Promise(resolve => setTimeout(resolve,delay))
    }
    // Even an immediate start needs two full service periods to reach frame two.
    const pauseBy = exiting ? performance.now()+4000 : undefined
    assert.equal((await press('自动运行',until(startBy))).status,'RUNNING')
    // Observe the page's own GET, not a synthetic fill or a separate API client.
    const deadline = Date.now()+12000
    do {
      data = await poll(undefined,until(pauseBy))
      assert.equal(data.status,'RUNNING')
    } while (!data.fills.length && data.quotes.length === 0 && Date.now() < deadline)
    if (exiting) assert.equal(data.quotes.length,1)
    assert.equal(data.fills.length,1)
    assert.equal(data.orders[0].status,'FILLED')
    assert.equal(data.fills[0].order_id,data.orders[0].order_id)
    assert.equal(data.accounts.find(a => a.currency === currency).shares,qty)
    const bought = data
    await page.getByRole('table',{name:'已入账成交'}).locator('tbody tr').waitFor(until(pauseBy))
    if (exiting) {
      const paused = await press('暂停',until(pauseBy))
      assert.deepEqual(paused.fills,bought.fills)
      const flat = await exerciseExit(page,paused,press,writes)
      const digest = checkFlat(flat)
      await checkNextSnapshot(flat)
      await page.close()
      if (hkExit) assert.equal(hkRuns,baseExit ? 0 : 1)
      assert.deepEqual(writes,[...(us ? [] : ['configure']),'start','pause','configure','exit','exit','exit'])
      assert.deepEqual(faults,[])
      return digest
    }
    if (manual) {
      data = await press('紧急停止')
      await page.getByText('紧急停止 · 已确认',{exact:true}).waitFor()
    } else {
      await page.locator('.state strong').filter({hasText:'已止损停机'}).waitFor()
      data = await poll()
      assert.equal(await page.getByText('紧急停止 · 已确认',{exact:true}).count(),0)
    }
    assert.deepEqual(data.fills,bought.fills)
    assert.deepEqual(data.orders,bought.orders)
    assert.deepEqual(data.quotes.slice(0,bought.quotes.length),bought.quotes)
  }
  const digest = checkTerminal(data)
  await checkPage(page,data,false)
  await page.locator('button[lang="en"]').click()
  await checkPage(page,data,true)
  await page.reload()
  assert.equal(checkTerminal(await poll()),digest)
  await checkPage(page,data,true)
  await page.locator('button[lang="zh-CN"]').click()
  for (let i=0; i<2; i++) assert.equal(checkTerminal(await poll()),digest)
  await checkPage(page,data,false)
  assert.deepEqual(writes,reopen ? [] : [...(us ? [] : ['configure']),'start',...(manual ? ['stop'] : [])])
  assert.deepEqual(faults,[])
  return digest
}

const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME,PATH:process.env.PATH,LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
let digest, hkGuard
try {
  const page = await browser.newPage({viewport:{width:offline ? 320 : 1280,height:900}})
  if (hkExit && !baseExit) hkGuard = await installHKExitGuard(page,origin)
  digest = await exercise(page,hkGuard)
} finally {
  await browser.close()
  hkGuard?.check() // Preserve the first blocked request even if closing interrupted a wait.
}
if (binding) console.log(route,reason,argument ?? 'intercepted')
else if (strategy) console.log(route,reason,argument,'· read only, 2 languages, 2 widths')
else if (trial) console.log(route,'· 4 real reads, 2 languages, 2 widths, intercepted faults, no writes')
else if (replay) console.log(route,'· 13 events, 2 languages, 2 widths, intercepted fault cases')
else if (navigation) console.log(route,'· 10 sections, 2 languages, 2 widths, no forwarded writes')
else if (synthetic) console.log('BROKER_REPORTS_SYNTHETIC · 15 intercepted reads, 7 clears and recoveries, no write requests')
else if (reports) console.log('BROKER_REPORTS · 1 read, 2 sources, no control requests')
else if (offline) console.log('BACKTEST · 3 service responses, 16 intercepted, 1 saved replay, no controls · separate mock pause and 503, no replay or forwarded writes')
else if (startConflict) console.log('START_CONFLICT · 2 pages, 1 start, 409 CONFIG_CHANGED, paused, no retry')
else if (saveConflict) console.log('SAVE_CONFLICT',reason,'· lower cap preserved, fresh edit confirmed, no retry')
else if (delayed) console.log(route,'DELAYED_REOPEN · PAUSED, 4999 ms, 1 fill, 2 languages, no write requests')
else if (buyLimit) console.log(route,'BUY_LIMIT · 1 rejection, no fills')
else if (hold) console.log(route,reason,'· no orders or fills')
else if (exiting) console.log(route,baseExit ? 'EXIT --base · 2 sales' : 'EXIT · 2 sales',digest)
else if (exitReopen) console.log(route,'EXIT_REOPEN · PAUSED, 1 reconciliation, no writes')
else console.log(route,reason,reopen ? 'reopened' : 'stopped',digest)
