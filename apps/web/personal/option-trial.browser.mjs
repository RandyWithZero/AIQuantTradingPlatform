import assert from 'node:assert/strict'
import {observePolling} from './navigation.browser.mjs'
import {readState} from './state.mjs'

// Independent expectations from the four synthetic books, in local currency.
const expected = {
  'US-C':['USD','1.00','1.05','+3.00','10003.00','100','100','09:35'],
  'US-P':['USD','1.30','1.25','−3.85','9996.15','37','75','09:35'],
  'HK-C':['HKD','0.82','0.90','+2.00','10002.00','50','50','13:05'],
  'HK-P':['HKD','1.24','1.26','−1.20','9998.80','40','60','13:05'],
}

export async function exerciseOptionTrial(page,origin) {
  const state = origin+'/api/state'
  const endpoint = origin+'/api/option-trial/'
  const assets = new Set(['/','/app.js','/app.css'].map(path => origin+path))
  const faults = [], served = [], intercepted = []
  let next
  page.on('pageerror',error => faults.push(error.name))
  page.on('request',r => { if (r.method() !== 'GET') faults.push(r.method()) })
  await page.addInitScript(observePolling)
  await page.route('**/*',route => {
    const r = route.request()
    if (r.method() === 'GET' && r.postData() === null) {
      if (assets.delete(r.url()) || r.url() === state) return route.continue()
      if (next && r.url() === endpoint+next.id) {
        const {id,mock} = next
        next = null
        if (!mock) {
          served.push(id)
          return route.continue()
        }
        intercepted.push(id)
        return route.fulfill(mock)
      }
    }
    faults.push('unexpected request')
    return route.abort()
  })
  const poll = () => page.waitForResponse(r => r.url() === state)
  const [first] = await Promise.all([poll(),page.goto(origin)])
  const initial = readState(await first.json())
  assert.equal(initial.status,'PAUSED')
  await page.getByRole('link',{name:'期权试算',exact:true}).click()
  await page.evaluate(() => { window.navReads.armed = true })
  const panel = page.locator('#option-trial')
  const article = panel.locator('article')
  const error = panel.locator('[role=alert]')
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  const button = panel.locator('button')
  const selects = panel.locator('select')
  const empty = async () => assert.equal(await panel.locator('article,table,dd').count(),0)
  async function select(id) {
    for (const [i,value] of id.split('-').entries()) {
      const input = selects.nth(i)
      if (await input.inputValue() !== value) {
        await input.selectOption(value)
        await empty()
        assert.equal(await error.count(),0)
      }
    }
    assert.deepEqual(await page.locator('select[name=route] option').evaluateAll(nodes => nodes.map(n => n.value)),
      ['US-S','HK-S'])
  }
  async function load(id,mock) {
    assert.ok(!next)
    next = {id,mock}
    const [response] = await Promise.all([page.waitForResponse(r => r.url() === endpoint+id),button.click()])
    assert.equal(response.status(),mock?.status ?? 200)
    assert.equal(next,null)
    return response.json()
  }
  async function check(id,open=false) {
    await article.waitFor()
    const [currency,buy,sell,net,cash,multiplier,shares,time] = expected[id]
    for (const width of [1280,320]) {
      await page.setViewportSize({width,height:900})
      for (const lang of ['zh-CN','en']) {
        await language(lang)
        const en = lang === 'en'
        const pnl = open ? (en ? 'Unknown' : '未知') : net
        const outcome = open ? (en ? 'Triggered · Open, no closing quote' : '已触发 · 缺平仓报价，未平') :
          (en ? 'Triggered · Closed' : '已触发 · 已平仓')
        const fees = open ? '1.00' : '2.00'
        assert.equal(await button.textContent(),en ? 'Run trial' : '开始试算')
        assert.equal(await article.locator('h3').textContent(),id+' · '+currency+' · '+(en ? 'Net P&L ' : '净盈亏 ')+pnl)
        assert.deepEqual(await article.locator('dt').allTextContents(),en ?
          ['Fees','Ending cash','Open contracts','Premium multiplier','Shares per contract'] :
          ['费用','试算余额','未平张数','权利金乘数','每张交割股数'])
        assert.deepEqual(await article.locator('dd').allTextContents(),
          [fees,open ? '9949.40' : cash,open ? '1' : '0',multiplier,shares])
        const cells = article.locator('td')
        assert.deepEqual(await cells.evaluateAll(nodes => nodes.map(n => n.dataset.label)),en ?
          ['Local session start','Trigger and outcome','Buy price','Closing price','Fees','Net P&L'] :
          ['当地开段时间','触发与结果','买入价','平仓价','费用','净盈亏'])
        const values = await cells.allTextContents()
        assert.deepEqual(values,['2026-03-09 '+time,outcome,buy,open ? '—' : sell,fees,pnl])
        assert.ok(await article.evaluate(node => document.documentElement.scrollWidth <= innerWidth &&
          [...node.querySelectorAll('h3,dd,dt,td span')].every(n => n.getClientRects().length &&
            n.scrollWidth <= n.clientWidth && getComputedStyle(n).visibility === 'visible')))
        console.log('TRIAL_DOM',id,width,lang,JSON.stringify(values))
      }
    }
    assert.deepEqual(faults,[])
  }
  const real = {}
  for (const id of Object.keys(expected)) {
    await select(id)
    real[id] = await load(id)
    console.log('TRIAL_REAL',JSON.stringify(real[id]))
    await check(id)
  }
  assert.deepEqual(served,Object.keys(expected))
  assert.deepEqual(readState(await (await poll()).json()),initial)

  // Intercepted cases only. No further trial requests reach the service.
  const open = structuredClone(real['HK-P'])
  const pending = {fees_minor:100,cash_minor:994940,net_minor:null}
  Object.assign(open,pending,{open_contracts:1})
  Object.assign(open.segments[0],pending,{outcome:'OPEN',exit_minor:null})
  open.segments[0].quote_ids.pop()
  await load('HK-P',{json:open})
  await check('HK-P',true)
  const wrongSession = structuredClone(real['HK-P'])
  assert.deepEqual(wrongSession.segments[0].session,['2026-03-09','13:05'])
  wrongSession.segments[0].session[1] = '09:35'
  for (const [reason,mock] of [
    ['503',{status:503,json:{error:'OPTION_TRIAL_UNAVAILABLE'}}],
    ['wrong route',{json:real['US-P']}],
    ['wrong session',{json:wrongSession}],
  ]) {
    assert.ok(await article.isVisible())
    assert.deepEqual(await load('HK-P',mock),mock.json)
    await error.waitFor()
    for (const lang of ['zh-CN','en']) {
      await language(lang)
      await empty()
      assert.equal(await error.textContent(),lang === 'en' ? 'Trial unavailable. No result to show.' : '试算不可用，暂无结果。')
    }
    console.log('TRIAL_CLEAR',reason)
    await load('HK-P',{json:real['HK-P']})
    await check('HK-P')
    assert.equal(await error.count(),0)
    console.log('TRIAL_RESTORED',reason)
  }

  // Hold an already decoded body, so aborting the transport alone cannot pass.
  await page.evaluate(() => {
    const original = window.fetch
    window.fetch = async (...args) => {
      if (args[0] !== '/api/option-trial/HK-P') return original(...args)
      window.fetch = original
      const response = await original(...args)
      const body = await response.json()
      response.json = () => new Promise(resolve => { window.releaseTrial = () => resolve(body) })
      return response
    }
  })
  await load('HK-P',{json:real['HK-P']})
  await page.waitForFunction(() => !!window.releaseTrial)
  await empty()
  await select('US-P')
  await load('US-P',{json:real['US-P']})
  await article.waitFor()
  assert.match(await article.locator('h3').textContent(),/^US-P /)
  await page.evaluate(() => window.releaseTrial())
  assert.deepEqual(readState(await (await poll()).json()),initial)
  await check('US-P')
  assert.equal(await error.count(),0)
  assert.deepEqual(intercepted,[...Array(8).fill('HK-P'),'US-P'])
  assert.deepEqual(served,Object.keys(expected))
  const stats = await page.evaluate(() => window.navReads)
  assert.equal(stats.extra,0)
  assert.equal(stats.fetches,stats.reads+served.length+intercepted.length)
  assert.deepEqual(faults,[])
  console.log('TRIAL_REQUESTS',JSON.stringify({served,intercepted,stats,writes:0,lateIgnored:true}))
}
