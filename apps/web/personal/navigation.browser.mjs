import assert from 'node:assert/strict'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {readState} from './state.mjs'

const sections = ['strategy','positions','performance','orders','events','backtest','broker-reports']
const labels = {
  'zh-CN':['策略配置','资金持仓','策略表现','订单成交','事件日志','离线回测','合成回报'],
  en:['Strategy settings','Cash & positions','Strategy results','Orders & fills','Event log','Offline backtest','Sample reports'],
}
const headings = {
  'zh-CN':['策略配置','资金、持仓与行情','策略表现','订单与风控','事件日志','股票离线回测','合成券商回报 · 只读'],
  en:['Strategy settings','Cash, positions and quotes','Strategy results','Orders and risk checks',
    'Event log','Offline stock backtest','Synthetic broker reports · Read only'],
}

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
    orders:[{...buy,side:'BUY',status:'FILLED',reason:null}],
    fills:[{...buy,execution_id:'nav-fill',fee_minor:100}],
    metrics:[{strategy:'demo',currency:'USD',net_minor:-100,fees_minor:100,return_bps:-1,
      win_rate_bps:null,max_drawdown_bps:1,realized_minor:0,closed_trades:0}],logs:[],
  }
}

// Observe the original interval and fetch synchronously. A spare tick cannot pay for a later read.
function observePolling() {
  const schedule = window.setInterval.bind(window)
  const send = window.fetch.bind(window)
  const stats = window.navReads = {armed:false,intervals:0,reads:0,extra:0}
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
  let reads = 0
  let clear = false
  let allowSetup = false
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
        return route.fulfill({json:clear ? {...sample,allowed_actions:null} : sample})
      }
    }
    if (allowSetup && request.method() === 'POST' && url === origin+'/api/control') {
      allowSetup = false
      writes.push(request.postDataJSON())
      return route.fulfill({json:sample})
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
    assert.deepEqual(data.allowed_actions,['configure','start','stop'])
    assert.equal(data.config.qty,10)
    for (const key of ['quotes','orders','fills','metrics','logs']) assert.deepEqual(data[key],[])
  }
  const stop = page.locator('button.stop')
  const menu = page.locator('.section-toggle')
  const links = page.locator('#desk-links a')
  const draft = page.locator('.desk input[type=number]').first()
  const backtest = page.locator('#backtest input').first()
  const alert = page.locator('.state [role=alert]')
  const press = key => page.keyboard.press(key)
  const focused = locator => locator.evaluate(node => node === document.activeElement)
  await links.first().waitFor()
  await page.locator('.actions button:first-child:enabled').waitFor()
  assert.equal(await page.locator('html').getAttribute('lang'),'zh-CN')
  assert.equal(assets.size,0)
  await page.evaluate(() => { window.navReads.armed = true })
  if (synthetic) {
    await page.getByRole('spinbutton',{name:'卖出股数'}).fill('4')
    allowSetup = true
    await page.getByRole('button',{name:'提交模拟卖出'}).click()
    await alert.waitFor()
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
    if (synthetic) {
      assert.equal(await alert.textContent(),en ? 'Sale unverified. Check orders and fills. Do not resubmit.' :
        '卖出未核实，请核对订单与成交，勿重发。')
      assert.ok(await draft.isDisabled())
      assert.ok(await page.getByRole('button',{name:en ? 'Submit simulated sale' : '提交模拟卖出'}).isDisabled())
      assert.equal(await page.getByText('nav-fill',{exact:true}).count(),1)
    } else {
      assert.equal(await draft.inputValue(),'11')
      assert.equal(await page.locator('.state .quiet').textContent(),en ?
        'Apply your changes before starting.' : '配置尚未应用，请先保存再启动。')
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
  for (const width of [1280,320]) {
    const narrow = width === 320
    await page.setViewportSize({width,height:900})
    for (const lang of ['zh-CN','en']) {
      const en = lang === 'en'
      await page.locator('button[lang="'+lang+'"]').click()
      assert.equal(await page.locator('html').getAttribute('lang'),lang)
      assert.equal(await page.evaluate(() => localStorage.getItem('quantlab.language')),lang)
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
          assert.equal(await links.locator('svg[aria-hidden=true] path[d]').count(),7)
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
        await preserved(en)
        await returnToStop()
      }
    }
  }
  const final = await poll()
  assert.deepEqual(readState(await final.json()),data)
  await preserved(true)
  if (synthetic) {
    async function cleared(en) {
      assert.equal(await page.locator('.state strong').textContent(),en ? 'State unavailable' : '状态不可用')
      assert.equal(await page.locator('nav,.desk,table,.book,#backtest,#broker-reports,input').count(),0)
      assert.doesNotMatch(await page.locator('main').textContent(),/nav-fill|nav-buy|9899\.00|13:30:00/)
      assert.ok(await stop.isDisabled())
      assert.equal(await alert.textContent(),en ? 'Sale unverified. Check orders and fills. Do not resubmit.' :
        '卖出未核实，请核对订单与成交，勿重发。')
    }
    clear = true
    await poll()
    await page.locator('.desk').waitFor({state:'detached'})
    await cleared(true)
    await page.locator('button[lang="zh-CN"]').click()
    await cleared(false)
    // Restore only through the scheduled read, then exercise the original suspend handler.
    clear = false
    await poll()
    await page.getByText('nav-fill',{exact:true}).waitFor()
    assert.ok(await draft.isDisabled())
    assert.ok(await stop.isEnabled())
    await page.evaluate(() => window.dispatchEvent(new Event('pagehide')))
    await cleared(false)
  }
  const stats = await page.evaluate(() => window.navReads)
  assert.equal(stats.intervals,1)
  assert.equal(stats.extra,0)
  assert.equal(reads,stats.reads)
  assert.equal(writes.length,synthetic ? 1 : 0)
  assert.deepEqual(faults,[])
}
