import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {chromium} from 'playwright-core'

const url = new URL('../dist/overnight/index.html',import.meta.url)
const allowed = new Set([url.href,new URL('app.css',url).href,new URL('app.js',url).href])
const html = readFileSync(url,'utf8')
const raw = html.split('<script id="report" type="application/json">')[1].split('</script>')[0]
const report = JSON.parse(raw)
const copy = new Map(readFileSync(new URL('messages.tsv',import.meta.url),'utf8')
  .trimEnd().split('\n').slice(1).map(line => line.split('\t').slice(4)))
const metrics = [
  ['net','Net P&L'],['fills','Fills'],['buy','Buy value'],['sell','Sell value'],
  ['total','Gross traded value'],['turnover','Two-sided turnover'],
  ['spread','Half-spread cost'],['slippage','Slippage cost'],
  ['fees','Total fees'],['shares','Final shares'],
  ['drawdown','Max drawdown'],['peak','Peak'],['trough','Trough'],
]
const full = 'Nine observations across two sessions. Fees are already included in equity.'
const gap = 'Opening equity, drawdown and both extrema are unavailable. Later quotes still support net P&L.'

function expectedCell(key, value) {
  if ((key === 'peak' || key === 'trough') && value !== 'NA')
    return [value.slice(0,10)+value.slice(11,-1),value]
  return [String(value),null]
}

async function check(page, locale, scenario, cost=1, missing=null) {
  const t = key => locale === 'en' ? key : copy.get(key)
  assert.equal(await page.locator('html').getAttribute('lang'),locale)
  assert.equal(await page.title(),'QuantLab · '+t('Overnight stock backtest'))
  assert.equal(await page.locator('.languages [aria-pressed=true]').getAttribute('lang'),locale)
  assert.equal(await page.locator('.languages').getAttribute('aria-label'),t('Language'))
  assert.equal(await page.locator('.bar span').textContent(),t('Read only'))
  assert.equal(await page.locator('h1').textContent(),t('Overnight stock backtest'))
  assert.equal(await page.locator('.intro span').textContent(),t('LOCAL_SIM · Synthetic sample')+' · UTC')
  assert.equal(await page.locator('.scope').textContent(),
    t('One synthetic stock per market. Local currencies are shown separately without FX conversion. Options not covered.'))
  assert.equal(await page.locator('.scenarios').getAttribute('aria-label'),t('Opening quote on day two'))
  assert.deepEqual(await page.locator('.scenarios button').allTextContents(),
    [t('Complete quotes'),t('Missing opening quote')])
  assert.equal(await page.locator('.scenarios [aria-pressed=true]').textContent(),
    t(scenario === 'gap' ? 'Missing opening quote' : 'Complete quotes'))
  assert.equal(await page.locator('.explanation').textContent(),t(scenario === 'gap' ? gap : full))
  assert.equal(await page.locator('#cost-label').textContent(),t('Cost multiplier'))
  assert.deepEqual(await page.locator('.costs button').allTextContents(),['0×','1×','2×'])
  assert.equal(await page.locator('.costs [aria-pressed=true]').textContent(),cost+'×')
  assert.equal(await page.locator('.cost-note').textContent(),
    t('Scales half-spread, slippage and fees together. Gross traded value excludes fees. Turnover compares buys plus sells with starting equity.'))
  assert.ok(await page.locator('.costs button,#cost-label,.cost-note').evaluateAll(nodes =>
    nodes.length === 5 && nodes.every(el => el.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
      el.scrollWidth <= el.clientWidth+1)))
  assert.equal(await page.locator('footer').textContent(),
    t('Synthetic source')+' · '+report.source+' · '+report.strategy+' · UTC')
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  const cards = await page.locator('section').evaluateAll(sections => sections.map(s => {
    const all = (root,selector) => Array.from(root.querySelectorAll(selector))
    const when = el => el.querySelector('time')?.dateTime ?? null
    for (const el of all(s,'h2,caption,th,td,time,b,small,.notice')) {
      if (!el.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
          (el.clientWidth && el.scrollWidth > el.clientWidth)) throw Error('Hidden or clipped '+el.tagName)
    }
    if (s.querySelector('.notice')) return {
      id:s.id, text:s.textContent, details:all(s,'table,time,td,[data-event],[data-metric]').length,
    }
    return {
      id:s.id, heading:s.querySelector('h2').textContent,
      columns:all(s,'thead th').map(th => th.textContent),
      captions:all(s,'caption').map(el => el.textContent),
      summary:all(s,'.summary tbody tr').map(row => [
        row.dataset.metric,row.querySelector('th').textContent,
        ...all(row,'td').map(td => [td.textContent,when(td)]),
      ]),
      points:all(s,'.points tbody tr').map(row => [
        row.dataset.event,when(row),row.querySelector('th').textContent,
        ...all(row,'td').map(td => [td.querySelector('b').textContent,td.querySelector('small').textContent,td.textContent]),
      ]),
    }
  }))
  assert.equal(cards.length,2)
  for (const [i,id] of ['US-S','HK-S'].entries()) {
    const market = report.markets[id]
    const heading = t(i ? 'HK stocks' : 'US stocks')+' '+id+(i ? 'HKD' : 'USD')
    if (id === missing) {
      assert.deepEqual(cards[i],{id,text:heading+t('Market data missing'),details:0})
      continue
    }
    const {strategy, hold} = market.scenarios[scenario][cost]
    const sides = [strategy,hold]
    assert.equal(hold.sell,'0.00')
    for (const side of sides) {
      if (cost === 0) assert.deepEqual([side.spread,side.slippage,side.fees],['0.00','0.00','0.00'])
      assert.equal(side.points.length,9)
      assert.equal(side.points[4].equity === 'NA',scenario === 'gap')
      assert.notEqual(side.net,'NA')
      for (const key of ['drawdown','peak','trough']) assert.equal(side[key] === 'NA',scenario === 'gap')
    }
    assert.deepEqual(cards[i],{
      id,heading,
      columns:[t('Metric'),t('Strategy'),t('Buy & hold'),'UTC',t('Strategy'),t('Buy & hold')],
      captions:[t('Cost multiplier')+' · '+cost+'×',t('Equity and cumulative fees')],
      summary:metrics.map(([key,label]) => [key,t(label),...sides.map(side => expectedCell(key,side[key]))]),
      points:strategy.points.map(({id,at},index) => [
        id,at,at.slice(0,10)+at.slice(11,-1),
        ...sides.map(side => {
          const p = side.points[index]
          const fees = t('Cumulative fees')+' '+p.fees
          return [p.equity,fees,p.equity+fees]
        }),
      ]),
    })
  }
}

async function suite(browser, width) {
  const context = await browser.newContext({viewport:{width,height:900}})
  const page = await context.newPage()
  const errors = []
  let requests = 0
  page.on('request', r => {
    requests++
    if (!allowed.has(r.url()) || r.method() !== 'GET') errors.push(r.resourceType())
  })
  page.on('websocket', () => errors.push('socket'))
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', m => { if (m.type() === 'error') errors.push(m.text()) })
  async function select(name, locale, scenario, cost=1, missing=null) {
    const before = requests
    await page.getByRole('button',{name,exact:true}).click()
    await check(page,locale,scenario,cost,missing)
    assert.equal(requests,before)
  }
  await page.goto(url.href)
  await page.locator('h1').waitFor()
  await check(page,'zh-CN','full')
  await select('缺开盘价','zh-CN','gap')
  await select('English','en','gap')
  await select('Complete quotes','en','full')
  await page.reload()
  await page.locator('h1').waitFor()
  await check(page,'en','full')
  await select('Missing opening quote','en','gap')
  await select('简体中文','zh-CN','gap')
  await select('正常行情','zh-CN','full')

  for (const cost of [0,2,1]) {
    await select(cost+'×','zh-CN','full',cost)
    await select('English','en','full',cost)
    await select('Missing opening quote','en','gap',cost)
    await select('简体中文','zh-CN','gap',cost)
    await select('正常行情','zh-CN','full',cost)
  }
  // Damage only the in-memory payload. Assert each transition before restoring
  // the original, including the unaffected market and all nine observations.
  const slot = page.locator('script#report')
  for (const route of ['US-S','HK-S']) {
    await select('0×','zh-CN','full',0)
    await slot.evaluate((node,id) => {
      const data = JSON.parse(node.textContent)
      delete data.markets[id].scenarios.full[0].strategy.fees
      node.textContent = JSON.stringify(data)
    },route)
    await select('English','en','full',0,route)
    await select('简体中文','zh-CN','full',0,route)
    await select('2×','zh-CN','full',2)
    await select('0×','zh-CN','full',0,route)
    await slot.evaluate((node,value) => {node.textContent = value},raw)
    await select('English','en','full',0)

    await slot.evaluate((node,id) => {
      const data = JSON.parse(node.textContent)
      delete data.markets[id].scenarios.gap[2].hold
      node.textContent = JSON.stringify(data)
    },route)
    await select('Missing opening quote','en','gap',0)
    await select('2×','en','gap',2,route)
    await select('简体中文','zh-CN','gap',2,route)
    await select('正常行情','zh-CN','full',2)
    await select('缺开盘价','zh-CN','gap',2,route)
    await slot.evaluate((node,value) => {node.textContent = value},raw)
    await select('English','en','gap',2)
    await select('简体中文','zh-CN','gap',2)
    await select('正常行情','zh-CN','full',2)
    await slot.evaluate((node,id) => {
      const data = JSON.parse(node.textContent)
      delete data.markets[id].scenarios.full[1]
      node.textContent = JSON.stringify(data)
    },route)
    await select('1×','zh-CN','full',1,route)
    await select('English','en','full',1,route)
    await slot.evaluate((node,value) => {node.textContent = value},raw)
    await select('简体中文','zh-CN','full',1)
  }
  await context.close()
  assert.deepEqual(errors,[])
}

assert.ok(process.env.CHROME_PATH)
const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME,PATH:process.env.PATH,LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
let failed = false
try {
  assert.equal(browser.version(),'149.0.7827.55')
  for (const width of [1280,360,320]) {
    await suite(browser,width)
    console.log('checked',width)
  }
} catch (error) {
  failed = true
  throw error
} finally {
  try { await browser.close() } catch (error) { if (!failed) throw error }
}
