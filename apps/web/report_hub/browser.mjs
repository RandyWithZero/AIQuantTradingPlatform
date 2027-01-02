import assert from 'node:assert/strict'
import {mkdirSync, readFileSync} from 'node:fs'
import {join} from 'node:path'
import {chromium} from 'playwright-core'

const dist = new URL('../dist/',import.meta.url)
const allowed = new Set(['index.html','skipped.html','app.css','app.js'].map(path => new URL(path,dist).href))
const titles = {
  backtest:['股票回测','Stock backtest'],
  overnight:['跨日股票回测','Overnight stock backtest'],
  option_replay:['期权事件回放','Option event replay'],
}
const originals = {}
for (const name of Object.keys(titles)) {
  const file = new URL('../../../'+name+'/apps/web/dist/'+name+'/index.html',import.meta.url)
  originals[name] = JSON.parse(readFileSync(file,'utf8').split('type="application/json">')[1].split('</script>')[0])
}
const shots = process.env.HUB_SHOTS
if (shots) mkdirSync(shots)

async function suite(browser,width) {
  const context = await browser.newContext({viewport:{width,height:900}})
  const page = await context.newPage()
  const errors = []
  let requests = 0
  page.on('request', r => {
    requests++
    if (!allowed.has(r.url().split('#')[0]) || r.method() !== 'GET') errors.push(r.resourceType())
  })
  page.on('websocket', () => errors.push('socket'))
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()) })
  const find = selector => page.locator(selector)
  const click = selector => find(selector).click()
  const text = selector => find(selector).textContent()
  const cells = selector => find(selector).allTextContents()
  async function layout() {
    assert.deepEqual(await page.evaluate(() => {
      const bad = []
      if (document.documentElement.scrollWidth > innerWidth) bad.push('document')
      for (const el of document.querySelectorAll('button, h1, h2, td, th, .notice, .jump a, .return span')) {
        const r = el.getBoundingClientRect()
        if (!r.width || !r.height || r.left < -1 || r.right > innerWidth+1 ||
            el.scrollWidth > el.clientWidth+1) bad.push(el.tagName)
      }
      return bad
    }),[])
    assert.deepEqual(errors,[])
  }
  async function capture(id) {
    if (shots) await page.screenshot({path:join(shots,width+'-'+id+'.png'),fullPage:true})
  }
  async function language(en) {
    const lang = en ? 'en' : 'zh-CN'
    await click('.languages [lang="'+lang+'"]')
    await find('html[lang="'+lang+'"] .languages [lang="'+lang+'"][aria-pressed=true]').waitFor()
  }
  async function menu(en) {
    await find('.picker').waitFor()
    assert.equal(await text('h1'),en ? 'Offline reports' : '离线报告')
    assert.equal(await text('.view'),en ? 'View report →' : '查看报告 →')
    assert.deepEqual(await cells('legend'),en ? ['Market','Report type'] : ['市场','报告品种'])
    assert.deepEqual(await cells('[data-market]'),en ? ['US market USD','Hong Kong market HKD']
      : ['美国市场 USD','香港市场 HKD'])
    assert.deepEqual(await cells('[data-product]'),en ? [
      'Single-day stocksRevisions, fills and fees','Overnight stocksNine observations and drawdown',
      'Option replayCall and put event histories',
    ] : ['单日股票修订时点、逐笔成交与费用','跨日股票九点权益与最大回撤','期权回放看涨、看跌合约的事件明细'])
    assert.equal(await find('[data-state],.notice,section,table,ol,.scenarios,.jump,time,footer').count(),0)
    await layout()
  }
  async function open(market,kind,state) {
    await click('[data-market="'+market+'"]')
    await click('[data-product="'+kind+'"]')
    await click('.view')
    await find('[data-state="'+state+'"]').waitFor()
    assert.equal(new URL(page.url()).hash,'#'+market+'/'+kind)
    await layout()
  }
  async function back(market,kind,en) {
    assert.equal(await text('.return button'),en ? '← Back to reports' : '← 返回报告列表')
    await click('.return button')
    await menu(en)
    assert.equal(await find('[data-market][aria-pressed=true]').getAttribute('data-market'),market)
    assert.equal(await find('[data-product][aria-pressed=true]').getAttribute('data-product'),kind)
  }
  async function empty(en,state) {
    await find('[data-state="'+state+'"]').waitFor()
    const labels = state === 'skipped' ? ['未运行','Not run'] : ['报告缺失或无效','Report missing or invalid']
    assert.equal(await text('.notice'),labels[Number(en)])
    assert.equal(await find('section,table,ol,.scenarios,.jump,time,.explanation,footer,dd').count(),0)
    await layout()
  }
  async function ready(market,kind,en,mode=kind === 'backtest' ? 'original' : 'full') {
    const options = kind === 'option_replay'
    const ids = options ? [market+'-C',market+'-P'] : [market+'-S']
    assert.equal(await text('h1'),titles[kind][Number(en)])
    assert.deepEqual(await find('section').evaluateAll(rows => rows.map(r => r.id)),ids)
    assert.deepEqual(await cells('h2 span'),ids.map(() => market === 'US' ? 'USD' : 'HKD'))
    assert.equal(await find('.notice,.error').count(),0)
    const data = originals[kind]
    if (options) {
      assert.deepEqual(await cells('.event b'),data.contracts.filter(c => c.market === market)
        .flatMap(c => c.events.map(row => row.event_id)))
      await find('.jump a').last().click()
      assert.equal(await page.evaluate(() => document.activeElement.id),market+'-P-heading')
      assert.equal(new URL(page.url()).hash,'#'+market+'/'+kind)
    } else {
      const pair = data.markets[ids[0]].scenarios[mode]
      const legs = [pair.strategy,pair.hold]
      assert.deepEqual(await cells('[data-metric="net"] td'),legs.map(l => l.net ?? '—'))
      if (kind === 'overnight') {
        const gap = mode === 'gap'
        for (const leg of legs) assert.equal(leg.points.length,9)
        assert.deepEqual(await cells('.points td b'),pair.strategy.points.flatMap((_,i) =>
          legs.map(l => l.points[i].equity)))
        assert.deepEqual(await cells('.points td small span'),pair.strategy.points.flatMap((_,i) =>
          legs.map(l => l.points[i].fees)))
        assert.deepEqual(await cells('.gap td b'),gap ? ['NA','NA'] : [])
        if (gap) {
          for (const leg of legs) assert.ok(leg.points.slice(5).every(p => p.equity !== 'NA'))
          assert.equal(await text('.scenarios [aria-pressed=true]'),en ? 'Missing opening quote' : '缺开盘价')
          for (const key of ['drawdown','peak','trough'])
            assert.deepEqual(await cells('[data-metric="'+key+'"] td'),['NA','NA'])
        }
      } else {
        assert.deepEqual(await cells('.strategy .marks dd'),pair.strategy.marks.map(v => v ?? '—'))
        assert.deepEqual(await cells('.basis time'),[data.markets[ids[0]].cutoff, pair.available].filter(Boolean))
        assert.equal(await find('.points,.explanation').count(),0)
      }
    }
    await layout()
  }

  async function staleScenario(market,kind,en,fault) {
    const remove = fault === 'remove-slot'
    const day = kind === 'backtest'
    const original = day ? ['原始行情','Original'] : ['正常行情','Complete quotes']
    const alternate = day ? ['提前修订','Before cutoff'] : ['缺开盘价','Missing opening quote']
    const select = labels => page.getByRole('button',{name:labels[Number(en)],exact:true}).click()
    await open(market,kind,'ready')
    await ready(market,kind,en)
    if (!remove) {
      await select(alternate)
      await ready(market,kind,en,day ? 'corrected' : 'gap')
    }
    assert.ok((await cells('[data-metric="net"] td')).some(v => /\d/.test(v)))
    assert.ok((await cells('section time')).some(v => /\d/.test(v)))
    const before = page.url()
    await find('script#'+kind).evaluate((node,route) => {
      const raw = node.textContent
      window.restoreReportSlot = () => {
        node.textContent = raw
        if (!node.isConnected) document.body.append(node)
      }
      if (!route) return node.remove()
      const data = JSON.parse(raw)
      delete data.markets[route]
      node.textContent = JSON.stringify(data)
    },remove ? null : market+'-S')
    await select(remove ? alternate : original)
    await empty(en,'missing')
    assert.equal(page.url(),before)
    // The missing view contains no digits. Also catch orphan amounts or
    // timestamps left outside their original table or time element.
    assert.equal(/\d/.test(await text('#app')),false)
    await page.evaluate(() => {
      window.restoreReportSlot()
      delete window.restoreReportSlot
    })
    await back(market,kind,en)
  }

  await page.goto(new URL('index.html',dist).href)
  await menu(false)
  await language(true)
  await page.reload()
  await menu(true)
  const loaded = requests
  for (const en of [false,true]) {
    await language(en)
    await menu(en)
    await capture(en ? 'en-menu' : 'zh-menu')
    for (const market of ['US','HK']) {
      for (const kind of Object.keys(titles)) {
        const id = (en ? 'en-' : 'zh-')+market+'-'+kind
        await open(market,kind,'ready')
        await ready(market,kind,en)
        await capture(id)
        if (kind === 'overnight') {
          await page.getByRole('button',{name:en ? 'Missing opening quote' : '缺开盘价',exact:true}).click()
          await ready(market,kind,en,'gap')
          await capture(id+'-gap')
          await language(!en)
          await ready(market,kind,!en,'gap')
          await language(en)
          await ready(market,kind,en,'gap')
        }
        await back(market,kind,en)
        if (kind !== 'option_replay') {
          await staleScenario(market,kind,en,'remove-slot')
          await staleScenario(market,kind,en,'remove-market')
        }
      }
    }
  }
  // In-memory faults only. Check the intermediate state, before switching back.
  await open('US','option_replay','ready')
  await find('script#option_replay').evaluate(node => node.remove())
  await language(false)
  await empty(false,'missing')
  await capture('zh-missing')
  await language(true)
  await empty(true,'missing')
  await capture('en-missing')
  await back('US','option_replay',true)
  await open('HK','option_replay','missing')
  await empty(true,'missing')
  await back('HK','option_replay',true)
  await find('script#backtest').evaluate(node => {node.textContent = document.getElementById('overnight').textContent})
  await open('US','backtest','missing')
  await empty(true,'missing')
  await back('US','backtest',true)
  await open('HK','overnight','ready')
  await ready('HK','overnight',true)
  await back('HK','overnight',true)
  assert.equal(requests,loaded)

  await page.goto(new URL('skipped.html',dist).href)
  await find('.picker').waitFor()
  const skipped = requests
  for (const kind of Object.keys(titles)) {
    await language(false)
    await open('HK',kind,'skipped')
    await empty(false,'skipped')
    await capture('zh-'+kind+'-skipped')
    await language(true)
    await empty(true,'skipped')
    await capture('en-'+kind+'-skipped')
    await back('HK',kind,true)
  }
  assert.equal(requests,skipped)
  await context.close()
  assert.deepEqual(errors,[])
}

const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME,PATH:process.env.PATH,LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
let failed = false
try {
  assert.equal(browser.version(),'149.0.7827.55')
  for (const width of [1280,360,320]) await suite(browser,width)
} catch (error) {
  failed = true
  throw error
} finally {
  try { await browser.close() } catch (error) { if (!failed) throw error }
}
