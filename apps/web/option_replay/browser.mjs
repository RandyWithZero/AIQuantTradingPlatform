import assert from 'node:assert/strict'
import {chromium} from 'playwright-core'
import {expected, messages} from './expectations.mjs'

const url = new URL('../dist/option_replay/index.html', import.meta.url)
const allowed = new Set([url.href, new URL('app.css',url).href, new URL('app.js',url).href])
const labels = {
  POSITION:'Open position', PENDING:'Pending confirmation', CANCEL:'Cancel pending',
  EXERCISE:'Exercise', ASSIGNMENT:'Assignment', REVERSE:'Reversal',
  OBSERVE:'Observation', EXPIRY:'Expiry', LAPSE:'Lapse',
}
const signed = value => value > 0 ? '+'+value : String(value)

function contractView(c, t) {
  const call = c.id.endsWith('-C')
  const market = t(c.id.startsWith('US') ? 'US options' : 'HK options')
  const direction = t(call ? 'Buy' : 'Sell')+' · '+t(call ? 'Call' : 'Put')
  return {
    id:c.id, title:market+c.id+direction+c.currency,
    terms:['Initial contracts','Premium multiplier','Shares per contract'].map(t),
    quantities:[c.contracts,c.multiplier,c.delivery].map(String),
    events:c.events.map(row => {
      const link = row.reversed_by ? t('Reversed by {id}').replace('{id}',row.reversed_by)
        : row.target ? t(row.kind === 'CANCEL' ? 'Cancels {id}' : 'Reverses {id}').replace('{id}',row.target)
        : null
      const trio = ['Before','Change','After']
      return {
        id:row.event_id, action:t(labels[row.kind]), at:row.at, link,
        groups:[t('Cash (cents)'),t('Delivery (shares)')],
        fields:['Contracts','Remaining',...trio,...trio].map(t),
        values:[row.qty,row.remaining,row.cash_before_minor,signed(row.cash_delta_minor),
          row.cash_minor,row.shares_before,signed(row.shares_delta),row.shares].map(String),
      }
    }),
  }
}

async function check(page, locale, missing = false) {
  const t = messages(locale)
  assert.equal(await page.locator('html').getAttribute('lang'),locale)
  assert.equal(await page.title(),'QuantLab · '+t('Option event replay'))
  assert.equal(await page.locator('[aria-pressed=true]').getAttribute('lang'),locale)
  assert.equal(await page.locator('.languages').getAttribute('aria-label'),t('Language'))
  assert.equal(await page.locator('.bar span').textContent(),t('Read only'))
  const heading = t('Option event replay')
  const subtitle = t('LOCAL_SIM · Synthetic sample')+' · UTC'
  const scope = t('Synthetic events only. Options trading is disabled. This is neither a strategy backtest nor trading acceptance.')
  assert.equal(await page.locator('h1').textContent(),heading)
  assert.equal(await page.locator('.intro span').textContent(),subtitle)
  assert.equal(await page.locator('.scope').textContent(),scope)
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
  if (missing) {
    const message = t('Incomplete or invalid replay. All results hidden.')
    const alert = page.getByRole('alert')
    assert.ok(await alert.isVisible())
    assert.equal(await alert.textContent(),message)
    assert.equal(await page.locator('main').textContent(),heading+subtitle+scope+message)
    assert.equal(await page.locator('section,li,dd,time,a,.note').count(),0)
    return
  }
  assert.equal(await page.locator('[role=alert]').count(),0)
  assert.equal(await page.locator('.note').textContent(),t('Cash in local cents. Each contract starts separately.'))
  assert.equal(await page.locator('.jump').getAttribute('aria-label'),t('Jump to contract'))
  assert.deepEqual(await page.locator('.jump a').allTextContents(),expected.map(c => c.id+' · '+c.currency))
  assert.deepEqual(await page.locator('ol').evaluateAll(lists => lists.map(l => l.getAttribute('aria-label'))),
    expected.map(() => t('Event')))
  const cards = await page.locator('section').evaluateAll(sections => {
    const texts = (parent, selector) => Array.from(parent.querySelectorAll(selector), node => {
      if (!node.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
          node.scrollWidth > node.clientWidth && node.clientWidth > 0) throw Error('Hidden or clipped '+selector)
      return node.textContent
    })
    return sections.map(s => ({
      id:s.id, title:texts(s,'h2')[0], terms:texts(s,'.marks dt'), quantities:texts(s,'.marks dd'),
      events:Array.from(s.querySelectorAll('li'), row => ({
        id:texts(row,'.event b')[0], action:texts(row,'.event span')[0],
        at:texts(row,'time')[0], link:texts(row,'.event p')[0] ?? null,
        groups:texts(row,'.movement b'), fields:texts(row,'dt'), values:texts(row,'dd'),
      })),
    }))
  })
  assert.deepEqual(cards,expected.map(c => contractView(c,t)))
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
  const select = async (locale,missing) => {
    const baseline = requests
    const name = locale === 'en' ? 'English' : '简体中文'
    await page.getByRole('button',{name,exact:true}).click()
    await check(page,locale,missing)
    assert.equal(requests,baseline)
  }

  await page.goto(url.href)
  await page.locator('h1').waitFor()
  await check(page,'zh-CN')
  await select('en',false)
  for (const [from,to,contract,step] of [['en','zh-CN',3,4],['zh-CN','en',0,0]]) {
    await page.reload()
    await page.locator('h1').waitFor()
    await check(page,from)
    // Remove one event from the inert payload while the complete view is still mounted.
    const removed = await page.locator('#replay').evaluate((node,[i,j]) => {
      const data = JSON.parse(node.textContent)
      const [event] = data.contracts[i].events.splice(j,1)
      node.textContent = JSON.stringify(data)
      return event.event_id
    },[contract,step])
    assert.equal(removed,expected[contract].events[step].event_id)
    await select(to,true)
    await select(from,true)
    await select(to,true)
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
