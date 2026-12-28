import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {chromium} from 'playwright-core'

const file = name => new URL('../dist/backtest/' + name, import.meta.url)
const names = ['index', 'empty', 'US-S', 'HK-S']
const allowed = new Set([...names.map(n => n+'.html'), 'app.css', 'app.js'].map(n => file(n).href))
const scenarios = {
  original: ['原始行情', 'Original'],
  corrected: ['提前修订', 'Before cutoff'],
  'at-cutoff': ['截止时修订', 'At cutoff'],
  late: ['晚 1 毫秒', '1 ms late'],
}

const rows = readFileSync(new URL('messages.tsv', import.meta.url), 'utf8')
  .trimEnd().split('\n').slice(1).map(line => line.split('\t'))
const translations = new Map(rows.map(row => [row[4],row[5]]))
const routes = [['US-S','USD','US stocks',10], ['HK-S','HKD','HK stocks',100]]

// Include closed details and unlabelled text nodes before any further interaction.
// Expected labels come from the screen inventory, never the render dictionary.
function expectedText(name, report, scenario, en) {
  const t = key => {
    assert.ok(translations.has(key), key)
    return en ? key : translations.get(key)
  }
  const parts = ['QuantLab','SIMULATOR / A', t('Read only'), '简体中文 / English',
    t('Stock backtest'),t('LOCAL_SIM · Synthetic sample'),'· UTC',
    t('One synthetic stock per market. Local currencies are shown separately without FX conversion. Options not covered.'),
    ...Object.values(scenarios).map(pair => pair[en ? 1 : 0])]
  function ledgerText(result) {
    const marks = ['Initial equity','Last bar close','Final quote']
    marks.forEach((key,i) => parts.push(t(key),result.marks[i]))
    for (const f of result.fills) {
      parts.push(t(f.quantity > 0 ? 'Buy' : 'Sell'), f.signal, '→', f.quote, f.at,
        t('Share change'),f.quantity,t('Fill price'),f.price,t('Fee'),f.fee,
        t('Cash after fill'),f.cash,t('Half-spread cost'),f.spread,t('Slippage cost'),f.slippage)
    }
  }
  for (const [route,currency,title,lot] of routes) {
    parts.push(t(title),route,currency)
    if (name !== 'index' && name !== route) {
      parts.push(t(name === 'empty' ? 'Not run' : 'Market data missing'))
      continue
    }
    const market = report.markets[route]
    const {strategy,hold,basis,available} = market.scenarios[scenario]
    const revised = scenario === 'corrected' || scenario === 'at-cutoff'
    assert.equal(strategy.shares, revised ? lot : 0)
    assert.equal(hold.shares, lot)
    assert.equal(strategy.fills.length, revised ? 1 : 2)
    assert.equal(hold.fills.length, 1)
    parts.push(t('Metric'),t('Strategy'),t('Buy & hold'),
      t('Net P&L'),strategy.net,hold.net,t('Total fees'),strategy.fees,hold.fees,
      t('3-point max drawdown'),strategy.drawdown,hold.drawdown,
      t('Final shares'),strategy.shares,hold.shares,t('Strategy equity and fills'))
    ledgerText(strategy)
    parts.push(t('Buy & hold details'))
    ledgerText(hold)
    parts.push(t('Final decision inputs'),'·',basis.join(' / '),t('Cutoff'),market.cutoff)
    if (scenario !== 'original') parts.push(t('Revision available'),available)
  }
  parts.push(t('Drawdown uses only initial, last bar close and final quote equity. Fills include half-spread and slippage. Fees are charged separately.'),
    t('Synthetic source'),'·',report.source,'·',report.strategy,'· SHA-256',report.digest)
  return parts.join('')
}

async function ledger(scope, result, en) {
  assert.deepEqual(await scope.locator('.marks dd').allInnerTexts(), result.marks)
  const fills = scope.locator('.fill')
  assert.equal(await fills.count(), result.fills.length)
  for (const [i, f] of result.fills.entries()) {
    const row = fills.nth(i)
    assert.equal(await row.locator('time').innerText(), f.at)
    assert.equal(await row.locator('span').innerText(), f.signal+' → '+f.quote)
    assert.equal(await row.locator('b').innerText(), f.quantity > 0 ? (en?'Buy':'买入') : (en?'Sell':'卖出'))
    assert.deepEqual(await row.locator('dd').allInnerTexts(),
      [String(f.quantity), f.price, f.fee, f.cash, f.spread, f.slippage])
  }
}

async function check(page, name, report, scenario, en) {
  const {markets} = report
  const language = en ? 'en' : 'zh-CN'
  const selected = scenarios[scenario][en ? 1 : 0]
  await page.locator('.languages [lang="'+language+'"][aria-pressed=true]').waitFor()
  await page.getByRole('button', {name:selected, exact:true, pressed:true}).waitFor()
  assert.equal(await page.title(), en?'QuantLab · Stock backtest':'QuantLab · 股票回测')
  assert.equal(await page.locator('.languages').getAttribute('aria-label'), en?'Language':'语言')
  assert.equal(await page.locator('.scenarios').getAttribute('aria-label'), en?'Bar revision timing':'行情修订时点')
  const compact = text => text.replace(/\s+/g,'')
  assert.equal(compact(await page.locator('#app').textContent()), compact(expectedText(name,report,scenario,en)))
  assert.equal(await page.locator('html').getAttribute('lang'), language)
  assert.equal(await page.locator('h1').innerText(), en?'Stock backtest':'股票回测')
  assert.match(await page.locator('.scope').innerText(), en?/Options not covered/:/期权未覆盖/)
  assert.match(await page.locator('.intro').innerText(), en?/Synthetic sample/:/合成样例/)
  assert.equal(await page.locator('.scenarios [aria-pressed=true]').innerText(), selected)
  for (const [route, currency, key] of routes) {
    const title = en ? key : translations.get(key)
    const card = page.locator('#'+route)
    assert.ok((await card.locator('h2').innerText()).includes(title))
    assert.equal(await card.locator('h2 span').innerText(), currency)
    if (name !== 'index' && name !== route) {
      assert.equal(await card.locator('.notice').innerText(), name === 'empty'
        ? (en?'Not run':'未运行') : (en?'Market data missing':'本市场缺数据'))
      assert.ok(await card.locator('.notice').isVisible())
      assert.equal(await card.locator('table, dl, dd, .strategy, details, .fill, .basis, time').count(), 0)
      assert.doesNotMatch(await card.innerText(), /[0-9]/)
      continue
    }
    const market = markets[route]
    const data = market.scenarios[scenario]
    assert.equal(market.currency, currency)
    assert.deepEqual(await card.locator('tbody th').allTextContents(), en
      ? ['Net P&L','Total fees','3-point max drawdown','Final shares']
      : ['净收益','总手续费','三点最大回撤','期末股数'])
    for (const key of ['net','fees','drawdown','shares']) {
      const cells = card.locator('[data-metric="'+key+'"] td')
      assert.deepEqual(await cells.allInnerTexts(), [String(data.strategy[key]), String(data.hold[key])])
    }
    assert.equal(await card.locator('.basis b').innerText(), data.basis.join(' / '))
    assert.deepEqual(await card.locator('.basis time').allInnerTexts(),
      data.available ? [market.cutoff, data.available] : [market.cutoff])
    await ledger(card.locator('.strategy'), data.strategy, en)
    await card.locator('summary').click()
    await ledger(card.locator('details'), data.hold, en)
  }
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
    [...document.querySelectorAll('td, th, dd, dt, button, time, summary')].every(el => {
      const box = el.getBoundingClientRect()
      return box.width > 0 && box.height > 0 && box.left >= 0 && box.right <= innerWidth &&
        el.scrollWidth <= el.clientWidth + 1 && getComputedStyle(el).visibility === 'visible'
    })))
  for (const summary of await page.locator('details[open] summary').all()) await summary.click()
}

async function suite(browser, width, name) {
  const url = file(name+'.html')
  const raw = readFileSync(url, 'utf8').split('<script id="report" type="application/json">')[1].split('</script>')[0]
  const report = JSON.parse(raw)
  assert.deepEqual(Object.keys(report.markets).sort(),
    name === 'index' ? ['HK-S','US-S'] : name === 'empty' ? [] : [name])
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
  const button = text => page.getByRole('button', {name:text, exact:true})
  await page.goto(url.href)
  await page.locator('h1').waitFor()
  const before = requests
  await check(page, name, report, 'original', false)
  await button('English').click()
  await check(page, name, report, 'original', true)
  assert.equal(requests, before)
  await page.reload()
  await page.locator('h1').waitFor()
  const after = requests
  await check(page, name, report, 'original', true)
  for (const key of ['corrected', 'at-cutoff', 'late', 'original']) {
    await button(scenarios[key][1]).click()
    await check(page, name, report, key, true)
    await button('简体中文').click()
    await check(page, name, report, key, false)
    await button('English').click()
    await check(page, name, report, key, true)
  }
  await button('简体中文').click()
  await check(page, name, report, 'original', false)
  for (const key of ['late', 'at-cutoff', 'corrected', 'original']) {
    await button(scenarios[key][0]).click()
    await check(page, name, report, key, false)
  }
  assert.equal(requests, after)
  await context.close()
  assert.deepEqual(errors, [])
}

assert.ok(process.env.CHROME_PATH)
const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME, PATH:process.env.PATH, LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
let failed = false
try {
  assert.equal(browser.version(), '149.0.7827.55')
  for (const width of [1280, 360, 320]) for (const name of names) {
    await suite(browser, width, name)
    console.log('checked', width, name)
  }
} catch (error) {
  failed = true
  throw error
} finally {
  try { await browser.close() } catch (error) { if (!failed) throw error }
}
