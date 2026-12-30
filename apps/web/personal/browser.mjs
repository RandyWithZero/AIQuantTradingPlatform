// One authorized run against an already running, isolated personal demo.
// Synthetic cases intercept only in the test page. Never start a service or retry a control.
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {mkdirSync} from 'node:fs'
import {chromium} from 'playwright-core'
import {readState} from './state.mjs'
import {exerciseBacktest,exerciseConfirmedHK} from './backtest.browser.mjs'
import {exerciseReports} from './broker-reports.browser.mjs'
import {exerciseBuyLimit} from './buy-limit.browser.mjs'
import {exerciseExit} from './exit.browser.mjs'
import {exerciseNavigation,observePolling} from './navigation.browser.mjs'
import {exerciseOptionReplay} from './option-replay.browser.mjs'

const [route,reason,argument] = process.argv.slice(2)
const offline = route === 'BACKTEST'
const synthetic = route === 'BROKER_REPORTS_SYNTHETIC'
const reports = route === 'BROKER_REPORTS' || synthetic
const navigation = route === 'NAVIGATION' || route === 'NAVIGATION_SYNTHETIC'
const replay = route === 'US_OPTIONS' || route === 'HK_OPTIONS'
const shots = ['BROKER_REPORTS','NAVIGATION'].includes(route) && reason === '--screenshots' ? argument : null
const reopen = reports || navigation ? undefined : argument
const exiting = reason === 'EXIT'
const hkExit = exiting && route === 'HK-S'
const buyLimit = reason === 'BUY_LIMIT'
if (shots) assert.equal(process.argv.length,5)
else if (offline || reports || navigation || replay) assert.equal(process.argv.length,3)
else {
  assert.ok(['US-S','HK-S'].includes(route) && ['STOP','STOP_LOSS','EXIT','BUY_LIMIT'].includes(reason))
  if (exiting || buyLimit) assert.equal(process.argv.length,4)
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

async function checkPage(page,data,en) {
  const label = manual ? (en ? 'Manual emergency stop' : '已手动急停') :
    (en ? 'Stop-loss halt' : '已止损停机')
  await page.locator('.state strong').filter({hasText:label}).waitFor()
  assert.equal(await page.locator('.state strong').textContent(),'SIMULATOR / A · '+label)
  assert.equal(await page.locator('html').getAttribute('lang'),en ? 'en' : 'zh-CN')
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
}

async function exercise(page) {
  const writes = []
  const faults = []
  let reportReads = 0
  let stateReads = 0
  let hkRuns = 0
  page.setDefaultTimeout(18000)
  if (replay) return exerciseOptionReplay(page,origin,route.slice(0,2))
  if (navigation) return exerciseNavigation(page,origin,route === 'NAVIGATION_SYNTHETIC',shots)
  page.on('pageerror',error => faults.push(error.name))
  page.on('request',r => {
    if ((offline || hkExit) && r.method() === 'GET' && r.url() === origin+'/api/state') stateReads++
    if (reports && r.method() !== 'GET') writes.push(r.method())
    else if (reports && r.url() === origin+'/api/broker-reports') reportReads++
    else if (offline && r.method() === 'POST' && r.url() === origin+'/api/backtest') writes.push('backtest')
    else if (hkExit && r.method() === 'POST' && r.url() === origin+'/api/backtest') hkRuns++
    else if (!offline && r.method() === 'POST' && r.url() === origin+'/api/control') writes.push(r.postDataJSON().action)
    else if (r.method() !== 'GET' || !['/','/app.js','/app.css','/api/state'].some(p => origin+p === r.url()))
      faults.push('unexpected request')
  })
  const read = async (path,action,options) => {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin+path,options),action?.(),
    ])
    assert.equal(response.status(),200)
    return readState(await response.json())
  }
  const poll = (action,options) => read('/api/state',action,options)
  const press = (name,options) => read('/api/control',() => page.getByRole('button',{name,exact:true}).click(options))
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
  if (offline || hkExit) await page.addInitScript(observePolling)
  let data = await poll(() => page.goto(origin))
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
    checkTraffic(synthetic ? 6 : 1)
    return
  }
  async function checkPausedPoll(baseline) {
    const last = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
    const response = await last.response()
    assert.equal(response?.status(),200)
    assert.deepEqual(readState(await response.json()),baseline)
    const stats = await page.evaluate(() => window.navReads)
    assert.equal(stats.intervals,1)
    assert.equal(stats.reads,stateReads)
    assert.equal(stats.extra,0)
  }
  if (offline) {
    assert.equal(data.status,'PAUSED')
    assert.deepEqual(data.allowed_actions,['configure','start','stop'])
    await exerciseBacktest(page,origin,data)
    await checkPausedPoll(data)
    assert.deepEqual(writes,['backtest','backtest','backtest'])
    assert.deepEqual(faults,[])
    return
  }
  if (reopen) {
    assert.equal(checkTerminal(data),reopen)
  } else {
    assert.equal(data.status,'PAUSED')
    for (const key of ['orders','quotes','fills','metrics','logs']) assert.deepEqual(data[key],[])
    assert.ok(data.accounts.every(a => a.cash_minor === 1000000 && !a.shares && !a.reserved_minor))
    if (buyLimit) {
      await exerciseBuyLimit(page,data,press,poll,tape[0],qty,currency)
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
    if (hkExit) {
      // Sample a fresh scheduled GET after each step, outside the EXIT timing window.
      await exerciseConfirmedHK(page,origin,data,async expectedRuns => {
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
      await exerciseExit(page,paused,press,writes)
      if (hkExit) assert.equal(hkRuns,1)
      assert.deepEqual(writes,[...(us ? [] : ['configure']),'start','pause','configure','exit','exit','exit'])
      assert.deepEqual(faults,[])
      return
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
let digest
try {
  digest = await exercise(await browser.newPage({viewport:{width:offline ? 320 : 1280,height:900}}))
} finally {
  await browser.close()
}
if (replay) console.log(route,'· 13 events, 2 languages, 2 widths, intercepted fault cases')
else if (navigation) console.log(route,'· 8 sections, 2 languages, 2 widths, no forwarded writes')
else if (synthetic) console.log('BROKER_REPORTS_SYNTHETIC · 6 intercepted reads, 3 clears, no write requests')
else if (reports) console.log('BROKER_REPORTS · 1 read, 2 sources, no control requests')
else if (offline) console.log('BACKTEST · 3 responses')
else if (buyLimit) console.log(route,'BUY_LIMIT · 1 rejection, no fills')
else if (exiting) console.log(route,'EXIT · 2 sales')
else console.log(route,reason,reopen ? 'reopened' : 'stopped',digest)
