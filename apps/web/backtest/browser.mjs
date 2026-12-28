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

async function check(page, name, markets, scenario, en) {
  const language = en ? 'en' : 'zh-CN'
  const selected = scenarios[scenario][en ? 1 : 0]
  await page.locator('.languages [lang="'+language+'"][aria-pressed=true]').waitFor()
  await page.getByRole('button', {name:selected, exact:true, pressed:true}).waitFor()
  assert.equal(await page.locator('html').getAttribute('lang'), language)
  assert.equal(await page.locator('h1').innerText(), en?'Stock backtest':'股票回测')
  assert.match(await page.locator('.scope').innerText(), en?/Options not covered/:/期权未覆盖/)
  assert.match(await page.locator('.intro').innerText(), en?/Synthetic sample/:/合成样例/)
  assert.equal(await page.locator('.scenarios [aria-pressed=true]').innerText(), selected)
  for (const [route, currency, title] of [['US-S','USD',en?'US stocks':'美股'], ['HK-S','HKD',en?'HK stocks':'港股']]) {
    const card = page.locator('#'+route)
    assert.ok((await card.locator('h2').innerText()).includes(title))
    assert.equal(await card.locator('h2 span').innerText(), currency)
    if (name !== 'index' && name !== route) {
      assert.equal(await card.locator('.notice').innerText(), name === 'empty'
        ? (en?'Not run':'未运行') : (en?'Market data missing':'本市场缺数据'))
      assert.equal(await card.locator('table, dd, .fill, time').count(), 0)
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
  const {markets} = JSON.parse(raw)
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
  await check(page, name, markets, 'original', false)
  await button('English').click()
  await check(page, name, markets, 'original', true)
  assert.equal(requests, before)
  await page.reload()
  await page.locator('h1').waitFor()
  const after = requests
  await check(page, name, markets, 'original', true)
  if (name === 'index') {
    for (const key of ['corrected', 'at-cutoff', 'late']) {
      await button(scenarios[key][1]).click()
      await check(page, name, markets, key, true)
      await button('简体中文').click()
      await check(page, name, markets, key, false)
      await button('English').click()
      await check(page, name, markets, key, true)
    }
  }
  await button('简体中文').click()
  await check(page, name, markets, name === 'index' ? 'late' : 'original', false)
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
