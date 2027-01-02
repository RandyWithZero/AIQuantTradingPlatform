import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {readFileSync, writeFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {chromium} from 'playwright-core'
import {messages} from './messages.mjs'
import {keyboard, checkLanguage, layout, preferenceCases, roundTrip, twoPages} from './language-browser.mjs'
import {partial, observation} from './account-cases.mjs'
import {checkAccountCases} from './account-browser.mjs'
import {checkPaired} from './paired-browser.mjs'
import {gridEvidence,switchGrid} from './switch-browser.mjs'

const vite = process.argv[2] === 'status-vite'
if (!vite) {
  assert.equal(process.argv[2], 'status')
  execFileSync('node_modules/@esbuild/linux-x64/bin/esbuild',
    ['tests/harness.jsx','--bundle','--minify','--outfile=dist/harness.js'])
  writeFileSync('dist/test.html', readFileSync('index.html','utf8')
    .replace('dist/sample.js','harness.js').replace('src/status.css','../src/status.css'))
}
const out = process.env.OUTPUT || 'dist'
const file = name => pathToFileURL(resolve(name)).href
const sample = vite ? 'dist/vite/sample/index.html' : 'index.html'
const harness = vite ? 'dist/vite/harness/index.html' : 'dist/test.html'
const css = vite ? 'dist/vite/sample/status.css' : 'src/status.css'
const initialFiles = [sample, css, vite ? 'dist/vite/sample/sample.js' : 'dist/sample.js'].map(file)
const harnessFiles = [harness, vite ? 'dist/vite/harness/harness.js' : 'dist/harness.js',
  vite ? 'dist/vite/harness/status.css' : css].map(file)
const files = [...new Set([...initialFiles,...harnessFiles])]

// These expectations are independent of Status.tsx. Never infer the unit from a position.
const markets = [
  ['US stocks',  'USD · shares',    'Not connected'],
  ['US options', 'USD · contracts', 'Disabled'],
  ['HK stocks',  'HKD · shares',    'Not connected'],
  ['HK options', 'HKD · contracts', 'Disabled'],
]
const chineseMarkets = [
  ['美股', 'USD · 股', '未接入'],
  ['美国期权', 'USD · 张', '已禁用'],
  ['港股', 'HKD · 股', '未接入'],
  ['香港期权', 'HKD · 张', '已禁用'],
]
async function verifyMarkets(page, phase, locale, ages = {}) {
  const t = messages(locale)
  assert.equal(await page.getByRole('article').count(), markets.length)
  for (const [index, [name, unit, feature]] of (locale === 'en' ? markets : chineseMarkets).entries()) {
    const row = page.getByRole('article',{name,exact:true})
    assert.ok(await row.isVisible(), name)
    assert.ok(await row.locator('h3').isVisible())
    assert.equal(await row.locator('h3').evaluate(el => el.firstChild.textContent),name)
    const labels = ['Quote age','Integration test','Feature'].map(t)
    const glyph = index%2
      ? 'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M5 19 19 5'
      : 'M8 10l-3 3a5 5 0 0 0 6 6l3-3 M16 14l3-3a5 5 0 0 0-6-6l-3 3 M3 3l18 18'
    const expected = [unit, t(ages[markets[index][0]] ?? 'Missing'), t('Not run'), feature]
    const actual = await row.evaluate((article,{labels,market,glyph,probe}) => {
      const compact = innerWidth<=740
      // The fixture uses solid sRGB paint. Do not infer ink from a path box.
      function painted(color) {
        if (/^rgb\([\d., ]+\)$/.test(color)) return true
        const alpha = /^rgba\([\d., ]+, *([\d.]+)\)$/.exec(color)
        return !!alpha && Number(alpha[1])>0
      }
      function hasStroke({strokeWidth,strokeOpacity,stroke}) {
        return parseFloat(strokeWidth)>0 && parseFloat(strokeOpacity)>0 && painted(stroke)
      }
      function directText(label) {
        return label.childNodes.length===1 && label.firstChild.nodeType===Node.TEXT_NODE
      }
      function visible(node) {
        const range = document.createRange()
        range.selectNodeContents(node)
        const rect = node.nodeType===Node.TEXT_NODE ? range.getBoundingClientRect() : node.getBoundingClientRect()
        if (rect.width<=1 || rect.height<=1) return false
        for (let el=node.nodeType===Node.TEXT_NODE?node.parentElement:node; el; el=el.parentElement) {
          const style = getComputedStyle(el)
          if (style.visibility!=='visible' || style.opacity==='0' || style.clipPath!=='none') return false
        }
        return true
      }
      function hasInk({color,webkitTextFillColor}) {
        return painted(color) && painted(webkitTextFillColor)
      }
      function visibleText(node) {
        if (node.nodeType!==Node.TEXT_NODE || !visible(node)) return false
        // Resolve inheritance at the text owner. A sibling SVG can still have a visible stroke.
        const {color,webkitTextFillColor} = getComputedStyle(node.parentElement)
        const ink = {color,webkitTextFillColor}
        if (!hasInk(ink)) return false
        if (probe) for (const change of [{color:'rgba(23, 45, 59, 0)'},{webkitTextFillColor:'rgba(80, 100, 116, 0)'}]) {
          if (hasInk({...ink,...change})) throw Error('Missed invisible text '+Object.keys(change)[0])
        }
        return true
      }
      const columns = article.parentElement.querySelector('.columns')
      const cells = [...article.children]
      if (cells.length!==4 || columns.children.length!==4 || visible(columns)===compact)
        throw Error('Unexpected market layout')
      if (!compact) [market,...labels].forEach((label,i)=>{
        const header = columns.children[i]
        if (!visible(header) || !directText(header) || !visibleText(header.firstChild) || header.innerText!==label ||
            Math.abs(header.getBoundingClientRect().left-cells[i].getBoundingClientRect().left)>1)
          throw Error('Wrong column '+label)
      })
      const heading = cells.shift()
      const unit = heading.querySelector(':scope > small')
      if (heading.childNodes.length!==2 || !visibleText(heading.firstChild) ||
          !unit || !visible(unit) || ![...unit.childNodes].every(visibleText))
        throw Error('Invalid market heading')
      return [unit.textContent,...cells.map((cell,i)=>{
        const label = cell.querySelector(':scope > em')
        if (!label || label.textContent!==labels[i] || compact && (!directText(label) ||
            !visible(label) || !visibleText(label.firstChild)))
          throw Error('Missing label '+labels[i])
        if (compact && probe) {
          const copy = label.cloneNode(true)
          const wrapper = document.createElement('b')
          wrapper.style.opacity = '0'
          wrapper.append(copy.firstChild)
          copy.append(wrapper)
          if (copy.textContent!==labels[i] || directText(copy)) throw Error('Missed wrapped label')
        }
        const children = [...cell.childNodes]
        if (children.shift()!==label) throw Error('Unexpected prefix '+labels[i])
        if (i===2) {
          const icon = children.shift()
          if (!icon?.matches?.('svg[aria-hidden=true]') || !visible(icon) || icon.children.length!==1 ||
              !icon.firstElementChild.matches('path') || !visible(icon.firstElementChild) ||
              icon.firstElementChild.getAttribute('d')!==glyph || icon.textContent!=='')
            throw Error('Incorrect feature icon')
          const {strokeWidth,strokeOpacity,stroke} = getComputedStyle(icon.firstElementChild)
          const paint = {strokeWidth,strokeOpacity,stroke}
          if (!hasStroke(paint)) throw Error('Invisible feature stroke')
          if (probe) for (const change of [{strokeWidth:'0px'},{strokeOpacity:'0'},{stroke:'rgba(23, 45, 59, 0)'}]) {
            if (hasStroke({...paint,...change})) throw Error('Missed invisible stroke '+Object.keys(change)[0])
          }
        }
        // Reject even a single extra text node or badge before a missing quote.
        if (children.length!==1 || !visibleText(children[0]))
          throw Error('Invalid value '+labels[i])
        return children[0].textContent
      })]
    },{labels,market:t('Market'),glyph,probe:['sample-1280','sample-360','sample-320'].includes(phase)})
    console.log(JSON.stringify({phase, locale, name, expected, actual}))
    assert.deepEqual(actual, expected, name)
    for (const field of ['h3 small', 'span:nth-of-type(1)', 'span:nth-of-type(2)', 'span:nth-of-type(3)']) {
      assert.ok(await row.locator(field).isVisible(), name+' '+field)
    }
    assert.doesNotMatch(await row.innerText(), /SYNTH|Pass|通过/i)
  }
}
const evidence = gridEvidence(out)
const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME, PATH:process.env.PATH, LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
try {
  console.log('Chrome',browser.version())
  if (vite) assert.equal(browser.version(), '149.0.7827.55')
  await suite('zh-CN')
  await suite('en')
  evidence.finish()
} finally {
  await browser.close()
}

async function suite(locale) {
  const context = await browser.newContext({viewport:{width:1280,height:1000}})
  const page = await context.newPage()
  const t = messages(locale)
  const stale = locale === 'en' ? /Stale/ : /已失效/
  const checkMarkets = (tab, phase, ages, lang = locale) => verifyMarkets(tab,phase,lang,ages)
  page.setDefaultTimeout(30000)
  const unexpected = []
  const loaded = []
  let localGets = 0, requests = 0
  function monitor(page) {
    page.on('pageerror', e => unexpected.push(e.message))
    page.on('console', msg => { if (msg.type()==='error') unexpected.push(msg.text()) })
    page.on('websocket', () => unexpected.push('websocket'))
    page.on('request', r => {
      requests++
      if (!files.includes(r.url().split('#')[0]) || r.method()!=='GET') unexpected.push(r.method()+' '+r.resourceType())
      else {
        localGets++
        loaded.push(r.url().split('#')[0])
      }
    })
  }
  monitor(page)
  const status = page.getByRole('status')
  const switchBack = async verify => {
    if (verify !== false) return roundTrip(page,locale,() => requests,verify)
    const before = requests
    await keyboard(page,locale === 'en' ? 'zh-CN' : 'en')
    assert.equal(await page.locator('.book,[role=alert]').count(),0)
    await keyboard(page,locale)
    assert.equal(requests,before)
  }
  const book = page.getByRole('region',{name:t('Account values')})
  const checkHidden = async () => {
    assert.equal(await book.count(),0)
    assert.doesNotMatch(await page.locator('body').innerText(),/960\.00|12\.34|900\.00|60\.00|1000\.00|100\.00|[0-9]+ shares|Partially filled|部分成交|[0-9]+ 股|RECONCILE_REQUIRED|UNTRUSTED/)
  }
  const checkLayout = (name,verify) => layout(page,locale,shot,name,verify,() => requests)
  const shot = (name, tab = page) => tab.screenshot({path:out+'/'+locale+'-'+name+'.png',fullPage:true})
  const hiddenShots = async name => {
    for (const width of [1280,360,320]) {
      await page.setViewportSize({width,height:1000})
      await checkHidden()
      assert.match(await status.innerText(),stale)
      assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width)
      await shot(name+'-'+width)
    }
    await page.setViewportSize({width:1100,height:910})
  }
  await page.context().setOffline(false)
  await page.goto(file(sample),{waitUntil:'load'})
  await status.waitFor()
  await checkHidden()
  assert.equal(await page.evaluate(() => 'observe' in window), false)
  assert.deepEqual([...loaded].sort(), [...initialFiles].sort())
  assert.deepEqual(unexpected, [])
  await checkLanguage(page,'zh-CN')
  await keyboard(page,locale)
  assert.equal(await page.locator('header b').textContent(), 'SIMULATOR / A')
  assert.equal(await page.locator('header span').textContent(), t('Read only'))
  assert.match(await page.locator('.intro').innerText(), /LOCAL_SIM/)
  assert.equal(await page.locator('.book').count(), 0)
  console.log('S07 sample mounted without account values. First physical frame not observed.')
  await checkLayout('sample',async () => {
    await checkHidden()
    await checkMarkets(page, 'sample-'+page.viewportSize().width)
    await switchBack()
  })
  if (locale === 'en') {
    const markup = await page.locator('body').evaluate(body => {
      const copy = body.cloneNode(true)
      copy.querySelectorAll('script').forEach(node => node.remove())
      return copy.outerHTML
    })
    writeFileSync(out+'/WEB-01-sample.html', '<!doctype html><html lang="en"><head><meta charset="utf-8">'
      + '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
      + '<meta name="viewport" content="width=device-width, initial-scale=1"><title>QuantLab · Static sample</title>'
      + '<style>'+readFileSync(css,'utf8')+'</style></head>'+markup+'</html>')
  }
  await page.getByRole('heading',{name:t('Account snapshot')}).dblclick()
  const alreadyOffline = await page.evaluate(() => !navigator.onLine)
  await page.context().setOffline(true)
  if (alreadyOffline) {
    console.log('Docker browser already offline. Dispatching synthetic offline event.')
    await page.evaluate(() => window.dispatchEvent(new Event('offline')))
  }
  await status.filter({hasText:stale}).waitFor()
  await checkHidden()
  await checkMarkets(page, 'offline')
  await shot("stale")
  await page.context().setOffline(false)
  if (alreadyOffline) await page.evaluate(() => window.dispatchEvent(new Event("online")))
  await checkHidden()
  await checkMarkets(page, 'reconnected')
  console.log('PASS S07 offline, reconnect and repeated clicks')
  await page.setViewportSize({width:1100,height:910})
  const freshCase = async () => {
    await page.goto(file(harness),{waitUntil:'load'})
    await keyboard(page,locale)
  }
  const send = (input,event='read',timing) => page.evaluate(args => window.observe(args),{input,event,timing})
  const change = patch => ({...partial,body:{...partial.body,...patch}})
  const earlier = change({status:'ACCEPTED',cash:{USD:'1000.00'},reserved_usd:'100.00',
    position:{...partial.body.position,qty:'0'},batch_count:0})
  async function blockedReads(reason) {
    for (const [name,input] of [['identical',partial],['repeat',partial],['earlier',earlier]]) {
      await send(input)
      await checkHidden()
      assert.match(await status.innerText(),stale)
      console.log('PASS S07',reason,name,'hidden')
    }
  }
  for (const [name, input, expected] of [
    ['403',{...partial,code:403,body:{detail:'UNTRUSTED'}},'Read denied'],
    ['revoked',{...partial,read:{...partial.read,result:'REVOKED'}},'Read denied'],
    ['no proof',{...partial,read:undefined},'Read denied'],
    ['audit only',{...partial,read:{...partial.read,permission:'audit:read'}},'Read denied'],
    ['scope',{...partial,source:'OTHER'},'Invalid source or scope'],
    ['wrong account', change({account_id:'B'}),'Invalid snapshot'],
    ['wrong environment',change({environment:'PAPER'}),'Invalid snapshot'],
    ['version',change({schema_version:'2.0.0'}),'Invalid snapshot'],
    ['missing cash',change({cash:undefined}),'Invalid snapshot'],
    ['503',{...partial,code:503,body:{detail:'HOLD'}},'HOLD · Read failed'],
    ['500',{...partial,code:500},'Read failed'],
  ]) {
    await freshCase()
    await send(partial)
    await book.waitFor()
    await send(null,'start')
    await send(input)
    await book.waitFor({state:'detached'})
    assert.equal(await status.textContent(),t(expected))
    await checkHidden()
    console.log('PASS S26/S14',name)
    if (name==='403') await shot('denied')
    if (['scope','500','version'].includes(name)) await shot(name)
    await send(partial,'late')
    await checkHidden()
    assert.equal(await status.textContent(),t(expected))
    await blockedReads(name)
    if (name==='revoked') await hiddenShots('revoked-reread')
  }
  await freshCase()
  await send(change({hold:'RECONCILE_REQUIRED'}))
  await book.getByText(/RECONCILE_REQUIRED/).waitFor()
  await shot('hold')
  await checkLayout('hold',async () => assert.ok(await book.isVisible()))
  await send(null,'start')
  await send(null,'offline')
  await status.filter({hasText:stale}).waitFor()
  await send(partial,'late')
  await checkHidden()
  await blockedReads('offline')
  await hiddenShots('offline-reread')
  await freshCase()
  await send(partial)
  await book.waitFor()
  assert.match(await book.innerText(),locale === 'en' ? /Partially filled/ : /部分成交/)
  await send(null,'start')
  await send(null,'revoke')
  await send(partial,'late')
  await checkHidden()
  await blockedReads('revoke during read')

  // A distinct S01/S12 case starts at zero on a clean page.
  await freshCase()
  await send(earlier)
  await book.getByText(locale === 'en' ? '0 shares' : '0 股').waitFor()
  assert.match(await book.innerText(),locale === 'en' ? /Accepted/ : /已受理/)
  await shot('Accepted')
  await send({...earlier,body:{...earlier.body,status:'ACK'}})
  await book.getByText(t('Acknowledged')).waitFor()
  await shot('Acknowledged')
  await send(change({cash:{USD:'940.00'},reserved_usd:'40.00',position:{...partial.body.position,qty:'6'}}))
  await book.getByText(locale === 'en' ? '6 shares' : '6 股').waitFor()
  assert.match(await book.innerText(),/40\.00/)
  assert.match(await book.innerText(),locale === 'en' ? /Partially filled/ : /部分成交/)
  await shot('Partially')
  console.log('PASS S12 six-share partial snapshot')
  await send(change({status:'CANCEL_PENDING'}))
  await book.getByText(t('Cancellation pending')).waitFor()
  assert.match(await book.innerText(),/60\.00/)
  await shot('Cancellation')
  await send(change({status:'FILLED',cash:{USD:'900.00'},reserved_usd:'0.00',batch_count:2,
    position:{...partial.body.position,qty:'10'}}))
  await book.getByText('0.00',{exact:true}).waitFor()
  assert.match(await book.innerText(),locale === 'en' ? /10 shares/ : /10 股/)
  await shot('Filled')
  console.log('PASS S01/S07/S24 hold, late read, accepted, cancel pending, filled')
  const now = Date.parse('2026-01-05T14:30:00Z')
  for (const [age,delta,label] of [
    [4999,1,'Within window / Before expiry'],[5000,0,'Expired / Expired'],
    [-1,-1,'Future timestamp / Expired'],[undefined,undefined,'Missing / Unknown'],
  ]) {
    await send(partial,'read',{now,asOf:age===undefined ? undefined:now-age,expires:delta===undefined ? undefined:now+delta})
    assert.equal(await page.locator('aside').getAttribute('aria-label'),t('Synthetic timing'))
    await page.getByText(label.split(' / ').map(t).join(' / '),{exact:true}).waitFor()
    assert.equal(await page.locator('time').innerText(),locale === 'en'
      ? 'January 5, 2026 at 14:30:00.000 UTC' : '2026年1月5日 14:30:00.000 UTC')
    if (age === 4999) await shot('timing')
    console.log('PASS S15/S16',label)
  }
  await send(partial,'read',{asOf:now,expires:now+1})
  assert.equal(await page.locator('aside p').textContent(),t('Unknown')+' / '+t('Unknown'))
  assert.equal(await page.locator('aside time').textContent(),t('Unknown'))
  const vectors = [
    [4999,'Within window'], [5000,'Expired'], [-1,'Future timestamp'], [undefined,'Missing'],
  ]
  for (let round=0; round<vectors.length; round++) {
    const quotes = {}, ages = {}
    markets.forEach(([name], index) => {
      const [age, label] = vectors[(index+round) % vectors.length]
      if (age !== undefined) quotes[name] = now-age
      ages[name] = label
    })
    await page.evaluate(args => window.observe(args), {input:partial,clock:{now, quotes}})
    await checkTimingCleared()
    await checkMarkets(page, 'S15 rotation '+round, ages)
    await switchBack(async lang => {
      await checkTimingCleared()
      await checkMarkets(page,'S15 switch '+round,ages,lang)
    })
  }
  async function checkTimingCleared() {
    assert.equal(await page.locator('aside, time, [aria-label="Synthetic timing"], [aria-label="合成时序"]').count(),0)
    // Include text outside the root and across nodes. Signals legitimately say Unknown.
    const text = (await page.locator('body').textContent()).replace(/\s+/g,'')
    assert.doesNotMatch(text,/Synthetictiming|合成时序|January5,2026|2026年1月5日|14:30:00\.000|Beforeexpiry|未到期/)
    assert.doesNotMatch(text,/(?:Withinwindow|Expired|Futuretimestamp|Missing|Unknown|有效期内|已过期|未来时点|无行情|未知)\/(?:Expired|Unknown|已过期|未知)/)
  }
  await checkAccountCases({page, send, checkMarkets, shot, locale, t, switchBack,
    layout:checkLayout, requests:() => requests,
    open: async mode => {
      await page.goto(file(sample),{waitUntil:'load'})
      await page.goto(file(harness)+'#'+mode,{waitUntil:'load'})
      await keyboard(page,locale)
    },
  })
  // Navigate via the sample to load the independent test-only authority.
  await page.goto(file(sample),{waitUntil:'load'})
  await status.waitFor()
  await checkHidden()
  await keyboard(page,locale)
  await checkMarkets(page, 'sample after fixture')
  await page.goto(file(harness)+'#synthetic',{waitUntil:'load'})
  await keyboard(page,locale)
  await send(partial,'attested')
  await book.waitFor()
  await send(null,'offline')
  await blockedReads('synthetic, no evidence')
  await send(partial,'attested')
  await checkHidden()
  await send(null,'renew')
  await checkHidden()
  await send(partial)
  await checkHidden()
  await send(partial,'attested')
  await book.waitFor()
  assert.equal(await status.textContent(),t('Verified synthetic snapshot'))
  await shot('synthetic-recovery')
  console.log('PASS S07 independent fixture, current read and contiguous W41 -> W42')
  await checkPaired(page,file(sample),file(harness),locale,()=>requests)
  await page.close()
  await twoPages(context,file(harness)+'#synthetic',monitor,locale,observation('H2'))
  if (locale === 'zh-CN') {
    const clean = await browser.newContext()
    try {
      await preferenceCases(clean,file(sample),monitor,
        (name,tab) => tab.screenshot({path:out+'/'+name+'.png',fullPage:true}))
    } finally {
      await clean.close()
    }
  }
  await switchGrid({context,monitor,locale,evidence,verifyMarkets,requests:()=>requests,
    sample:file(sample),harness:file(harness),loaded,initialFiles,harnessFiles})
  await context.close()
  console.log(locale,'local GETs',localGets)
  assert.deepEqual(unexpected,[])
  console.log('PASS page-level writes=0 external requests=0 sockets=0 errors=0')
}
