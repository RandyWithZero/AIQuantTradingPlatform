import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {readFileSync, writeFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {pathToFileURL} from 'node:url'
import {chromium} from 'playwright-core'
import {partial} from './account-cases.mjs'
import {checkAccountCases} from './account-browser.mjs'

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
const files = [...initialFiles, file(harness), file(vite ? 'dist/vite/harness/harness.js' : 'dist/harness.js')]
if (vite) files.push(file('dist/vite/harness/status.css'))

// These expectations are independent of Status.tsx. Never infer the unit from a position.
const markets = [
  ['US stocks',  'USD · shares',    'Not connected'],
  ['US options', 'USD · contracts', 'Disabled'],
  ['HK stocks',  'HKD · shares',    'Not connected'],
  ['HK options', 'HKD · contracts', 'Disabled'],
]
async function checkMarkets(page, phase, ages = {}) {
  assert.equal(await page.getByRole('article').count(), markets.length)
  for (const [name, unit, feature] of markets) {
    const row = page.getByRole('article',{name,exact:true})
    assert.ok(await row.isVisible(), name)
    const expected = [unit, ages[name] ?? 'Missing', 'Not run', feature]
    const actual = await row.evaluate(article => [
      article.querySelector('h3 small')?.textContent,
      ...Array.from(article.querySelectorAll(':scope > span'), cell => cell.lastChild?.textContent),
    ])
    console.log(JSON.stringify({phase, name, expected, actual}))
    assert.deepEqual(actual, expected, name)
    for (const field of ['h3 small', 'span:nth-of-type(1)', 'span:nth-of-type(2)', 'span:nth-of-type(3)']) {
      assert.ok(await row.locator(field).isVisible(), name+' '+field)
    }
    assert.doesNotMatch(await row.innerText(), /SYNTH|Pass/i)
  }
}
const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME, PATH:process.env.PATH, LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
try {
  console.log('Chrome',browser.version())
  if (vite) assert.equal(browser.version(), '149.0.7827.55')
  const page = await browser.newPage({viewport:{width:1280,height:1000}})
  page.setDefaultTimeout(30000)
  const unexpected = []
  const loaded = []
  let localGets = 0
  page.on('pageerror', e => unexpected.push(e.message))
  page.on('console', msg => { if (msg.type()==='error') unexpected.push(msg.text()) })
  page.on('websocket', () => unexpected.push('websocket'))
  page.on('request', r => {
    if (!files.includes(r.url().split('#')[0]) || r.method()!=='GET') unexpected.push(r.method()+' '+r.resourceType())
    else {
      localGets++
      loaded.push(r.url().split('#')[0])
    }
  })
  const status = page.getByRole('status')
  const book = page.getByRole('region',{name:'Account values'})
  const checkHidden = async () => {
    assert.equal(await book.count(),0)
    assert.doesNotMatch(await page.locator('body').innerText(),/960\.00|12\.34|900\.00|60\.00|1000\.00|100\.00|[0-9]+ shares|Partially filled|RECONCILE_REQUIRED|UNTRUSTED/)
  }
  const shot = name => page.screenshot({path:out+'/'+name+'.png',fullPage:true})
  const hiddenShots = async name => {
    for (const width of [1280,360,320]) {
      await page.setViewportSize({width,height:1000})
      await checkHidden()
      assert.match(await status.innerText(),/Stale/)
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
  assert.equal(await page.locator('header b').textContent(), 'SIMULATOR / A')
  assert.equal(await page.locator('header span').textContent(), 'Read only')
  assert.match(await page.locator('.intro').innerText(), /LOCAL_SIM/)
  assert.equal(await page.locator('.book').count(), 0)
  console.log('S07 sample mounted without account values. First physical frame not observed.')
  for (const width of [1280,360,320]) {
    await page.setViewportSize({width,height:1000})
    await checkHidden()
    await checkMarkets(page, 'sample-'+width)
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width)
    assert.equal(await page.locator('a,button,[role=button],form,input,select,textarea,[contenteditable]').count(),0)
    await shot('sample-'+width)
  }
  await page.setViewportSize({width:1280,height:1000})
  const markup = await page.locator('body').evaluate(body => {
    const copy = body.cloneNode(true)
    copy.querySelectorAll('script').forEach(node => node.remove())
    return copy.outerHTML
  })
  writeFileSync(out+'/WEB-01-sample.html', '<!doctype html><html lang="en"><head><meta charset="utf-8">'
    + '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
    + '<meta name="viewport" content="width=device-width, initial-scale=1"><title>QuantLab · Static sample</title>'
    + '<style>'+readFileSync(css,'utf8')+'</style></head>'+markup+'</html>')
  await page.getByRole('heading',{name:'Account snapshot'}).dblclick()
  const alreadyOffline = await page.evaluate(() => !navigator.onLine)
  await page.context().setOffline(true)
  if (alreadyOffline) {
    console.log('Docker browser already offline. Dispatching synthetic offline event.')
    await page.evaluate(() => window.dispatchEvent(new Event('offline')))
  }
  await status.filter({hasText:/Stale/}).waitFor()
  await checkHidden()
  await checkMarkets(page, 'offline')
  await shot("stale")
  await page.context().setOffline(false)
  if (alreadyOffline) await page.evaluate(() => window.dispatchEvent(new Event("online")))
  await checkHidden()
  await checkMarkets(page, 'reconnected')
  console.log('PASS S07 offline, reconnect and repeated clicks')
  await page.setViewportSize({width:1100,height:910})
  const freshCase = () => page.goto(file(harness),{waitUntil:'load'})
  const send = (input,event='read',timing) => page.evaluate(args => window.observe(args),{input,event,timing})
  const change = patch => ({...partial,body:{...partial.body,...patch}})
  const earlier = change({status:'ACCEPTED',cash:{USD:'1000.00'},reserved_usd:'100.00',
    position:{...partial.body.position,qty:'0'},batch_count:0})
  async function blockedReads(reason) {
    for (const [name,input] of [['identical',partial],['repeat',partial],['earlier',earlier]]) {
      await send(input)
      await checkHidden()
      assert.match(await status.innerText(),/Stale/)
      console.log('PASS S07',reason,name,'hidden')
    }
  }
  for (const [name, input, expected] of [
    ['403',{...partial,code:403,body:{detail:'UNTRUSTED'}},'Read denied'],
    ['revoked',{...partial,read:{...partial.read,result:'REVOKED'}},'Read denied'],
    ['no proof',{...partial,read:undefined},'Read denied'],
    ['audit only',{...partial,read:{...partial.read,permission:'audit:read'}},'Read denied'],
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
    assert.equal(await status.textContent(),expected)
    await checkHidden()
    console.log('PASS S26/S14',name)
    if (name==='403') await shot('denied')
    await send(partial,'late')
    await checkHidden()
    assert.equal(await status.textContent(),expected)
    await blockedReads(name)
    if (name==='revoked') await hiddenShots('revoked-reread')
  }
  await freshCase()
  await send(change({hold:'RECONCILE_REQUIRED'}))
  await book.getByText(/RECONCILE_REQUIRED/).waitFor()
  await shot('hold')
  await send(null,'start')
  await send(null,'offline')
  await status.filter({hasText:/Stale/}).waitFor()
  await send(partial,'late')
  await checkHidden()
  await blockedReads('offline')
  await hiddenShots('offline-reread')
  await freshCase()
  await send(partial)
  await book.waitFor()
  assert.match(await book.innerText(),/Partially filled/)
  await send(null,'start')
  await send(null,'revoke')
  await send(partial,'late')
  await checkHidden()
  await blockedReads('revoke during read')

  // A distinct S01/S12 case starts at zero on a clean page.
  await freshCase()
  await send(earlier)
  await book.getByText('0 shares').waitFor()
  assert.match(await book.innerText(),/Accepted/)
  await send(change({cash:{USD:'940.00'},reserved_usd:'40.00',position:{...partial.body.position,qty:'6'}}))
  await book.getByText('6 shares').waitFor()
  assert.match(await book.innerText(),/40\.00/)
  assert.match(await book.innerText(),/Partially filled/)
  console.log('PASS S12 six-share partial snapshot')
  await send(change({status:'CANCEL_PENDING'}))
  await book.getByText('Cancellation pending').waitFor()
  assert.match(await book.innerText(),/60\.00/)
  await send(change({status:'FILLED',cash:{USD:'900.00'},reserved_usd:'0.00',batch_count:2,
    position:{...partial.body.position,qty:'10'}}))
  await book.getByText('0.00',{exact:true}).waitFor()
  assert.match(await book.innerText(),/10 shares/)
  console.log('PASS S01/S07/S24 hold, late read, accepted, cancel pending, filled')
  const now = Date.parse('2026-01-05T14:30:00Z')
  for (const [age,delta,label] of [
    [4999,1,'Within window / Before expiry'],[5000,0,'Expired / Expired'],
    [-1,-1,'Future timestamp / Expired'],[undefined,undefined,'Missing / Unknown'],
  ]) {
    await send(partial,'read',{now,asOf:age===undefined ? undefined:now-age,expires:delta===undefined ? undefined:now+delta})
    await page.getByText(label,{exact:true}).waitFor()
    console.log('PASS S15/S16',label)
  }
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
    await checkMarkets(page, 'S15 rotation '+round, ages)
  }
  await checkAccountCases({page, send, checkMarkets, shot,
    open: async mode => {
      await page.goto(file(sample),{waitUntil:'load'})
      await page.goto(file(harness)+'#'+mode,{waitUntil:'load'})
    },
  })
  // Navigate via the sample to load the independent test-only authority.
  await page.goto(file(sample),{waitUntil:'load'})
  await status.waitFor()
  await checkHidden()
  await checkMarkets(page, 'sample after fixture')
  await page.goto(file(harness)+'#synthetic',{waitUntil:'load'})
  await send(partial,'attested')
  await book.waitFor()
  await send(null,'offline')
  await blockedReads('synthetic, no evidence')
  await send(partial,'attested')
  await book.waitFor()
  assert.equal(await status.textContent(),'Verified synthetic snapshot')
  await shot('synthetic-recovery')
  console.log('PASS S07 independent fixture, current read and contiguous W41 -> W42')
  console.log('local GETs',localGets)
  assert.deepEqual(unexpected,[])
  console.log('PASS page-level writes=0 external requests=0 sockets=0 errors=0')
} finally {
  await browser.close()
}
