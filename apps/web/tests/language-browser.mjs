import assert from 'node:assert/strict'
import {messages} from './messages.mjs'

const names = {'zh-CN':'简体中文',en:'English'}
const key = 'quantlab.language'

export async function checkLanguage(page, locale, root = page, prefix = '') {
  assert.equal(await page.locator('html').getAttribute('lang'),locale)
  assert.equal(await page.title(),locale === 'en' ? 'QuantLab · Offline account sample' : 'QuantLab · 离线账户样例')
  const group = root.getByRole('group',{name:locale === 'en' ? 'Language' : '语言',exact:true})
  assert.equal(await group.count(),1)
  for (const [lang,name] of Object.entries(names)) {
    const button = group.getByRole('button',{name,exact:true,pressed:lang === locale})
    assert.ok(await button.isVisible())
    assert.equal(await button.getAttribute('type'),'button')
    assert.equal(await button.getAttribute('lang'),lang)
  }
  const t = messages(locale)
  const nav = root.getByRole('navigation',{name:t('Page sections'),exact:true})
  assert.equal(await nav.count(),1)
  assert.deepEqual(await nav.locator('button').allTextContents(),
    ['Page sections','Account snapshot','Market evidence','Unconnected sources'].map(t))
  assert.deepEqual(await nav.locator('button').evaluateAll(items =>
    items.map(el => [el.type,el.getAttribute('aria-controls')])),
    ['sections','account','market','sources'].map(id => ['button',prefix+id]))
  assert.equal(await nav.locator('[aria-current=location]').count(),1)
  assert.equal(await root.locator('a,button:not(.languages > button,nav > button,#'+prefix+'sections > button),[role=button],form,input,select,textarea,[contenteditable]').count(),0)
  assert.equal(await root.locator('button').count(),6)
}

export async function keyboard(page, locale) {
  const target = page.getByRole('button',{name:names[locale],exact:true})
  await target.focus()
  await page.keyboard.press(locale === 'en' ? 'Enter' : 'Space')
  assert.equal(await target.evaluate(el => el === document.activeElement && getComputedStyle(el).outlineStyle !== 'none'),true)
  await checkLanguage(page,locale)
}

export async function roundTrip(page, locale, requests, verify) {
  const before = requests()
  const other = locale === 'en' ? 'zh-CN' : 'en'
  const check = verify ?? (async () => assert.equal(await page.locator('.book,[role=alert]').count(),0))
  await check(locale)
  for (const lang of [other,locale]) {
    await keyboard(page,lang)
    await check(lang)
    assert.equal(requests(),before,'switch generated a request')
    assert.deepEqual(await page.evaluate(() => Object.entries(localStorage)),[[key,lang]])
  }
}

export async function focused(locator) {
  assert.ok(await locator.evaluate(el=>document.activeElement===el &&
    getComputedStyle(el).outlineStyle!=='none' && parseFloat(getComputedStyle(el).outlineWidth)>0))
}

export async function navigate(page, width, shot, name, root = page, prefix = '', inspect, target) {
  const url = page.url(), narrow = width<=960
  const t = messages(await page.locator('html').getAttribute('lang'))
  const toggle = root.locator('nav > button')
  const menu = root.locator('nav > div#'+prefix+'sections')
  const items = menu.locator('button')
  const press = key => page.keyboard.press(key)
  const labels = {account:'Account snapshot',market:'Market evidence',sources:'Unconnected sources'}
  let current = 'account'
  async function checkMenu(open) {
    assert.equal(await toggle.getAttribute('aria-controls'),prefix+'sections')
    assert.equal(await toggle.isVisible(),narrow)
    assert.equal(await toggle.getAttribute('aria-expanded'),String(open))
    assert.equal(await menu.count(),1)
    assert.equal(await menu.isVisible(),!narrow || open)
    for (let i=0; i<3; i++) assert.equal(await items.nth(i).isVisible(),!narrow || open)
    await inspect?.(open?'open':'closed',current)
  }
  // Legacy layouts can start at any section. The grid continues from the
  // selected language button without searching for a replacement focus.
  const english = root.locator('.languages button[lang=en]')
  if (root===page) {
    for (let i=0; i<8 && !await english.evaluate(el=>el===document.activeElement); i++) await press('Tab')
  } else {
    assert.ok(target==='zh-CN' || target==='en')
    await focused(root.locator('.languages button[lang="'+target+'"]'))
    if (target==='zh-CN') await press('Tab')
  }
  await focused(english)
  await press('Tab')
  if (narrow) {
    await checkMenu(false)
    await focused(toggle)
    await press('Space')
    await checkMenu(true)
    await focused(toggle)
    await press('Tab')
    await focused(items.first())
    await shot(name+'-nav-'+width)
    await focused(items.first())
    await press('Escape')
    await focused(toggle)
    await checkMenu(false)
  }
  for (const [index,id] of ['market','sources','account'].entries()) {
    // Shift+Tab from a non-tabbable heading returns to the last visible
    // navigation control. Escape already returned to the narrow toggle.
    if (index) await press('Shift+Tab')
    if (narrow) {
      await focused(toggle)
      await press('Enter')
      await checkMenu(true)
      await focused(toggle)
      await press('Tab')
    }
    let position = narrow || !index ? 0 : 2
    const destination = (index+1)%3
    await focused(items.nth(position))
    while (position!==destination) {
      const forward = position<destination
      await press(forward?'Tab':'Shift+Tab')
      position += forward?1:-1
      await focused(items.nth(position))
    }
    await checkMenu(narrow)
    const button = items.nth(destination)
    assert.equal(await button.getAttribute('aria-controls'),prefix+id)
    await focused(button)
    await press('Enter')
    const title = root.locator('main '+(id==='account'?'h1':'h2')+'#'+prefix+id)
    await focused(title)
    assert.equal(await title.innerText(),t(labels[id]))
    assert.equal(await root.locator('nav [aria-current=location]').getAttribute('aria-controls'),prefix+id)
    assert.equal(page.url(),url)
    current = id
    await checkMenu(false)
    await focused(title)
  }
  await page.evaluate(() => window.scrollTo(0,0))
}

export async function layout(page, locale, shot, name, verify, requests) {
  const previous = page.viewportSize()
  for (const width of [1280,360,320]) {
    await page.setViewportSize({width,height:1000})
    await verify()
    await checkLanguage(page,locale)
    const before = requests()
    await navigate(page,width,shot,name)
    await verify()
    assert.equal(requests(),before,name+' navigation generated a request')
    await bounds(page,width)
    await shot(name+'-'+width)
  }
  await page.setViewportSize(previous)
}

export async function bounds(page,width) {
  const problems = await page.evaluate(() => {
    const bad = []
    for (const el of document.querySelectorAll('strong,nav,button,h1,h2,h3,article,dt,dd,p,small,footer,aside,span,time')) {
      const rect = el.getBoundingClientRect()
      if (!rect.width || !rect.height) continue
      if (rect.left < 0 || rect.right > innerWidth || el.scrollWidth > el.clientWidth+1 ||
          el.scrollHeight > el.clientHeight+1) bad.push(el.outerHTML)
    }
    return bad
  })
  assert.deepEqual(problems,[])
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width)
}

export async function preferenceCases(context, url, monitor, shot) {
  async function open(setup) {
    const tab = await context.newPage()
    monitor(tab)
    if (setup) await tab.addInitScript(setup)
    await tab.goto(url,{waitUntil:'load'})
    await tab.getByRole('status').waitFor()
    return tab
  }
  const first = await open()
  await checkLanguage(first,'zh-CN')
  await first.keyboard.press('Tab')
  assert.equal(await first.evaluate(() => document.activeElement.lang),'zh-CN')
  await first.keyboard.press('Tab')
  assert.equal(await first.evaluate(() => document.activeElement.lang),'en')
  await first.keyboard.press('Enter')
  await checkLanguage(first,'en')
  await first.reload()
  await checkLanguage(first,'en')
  await first.close()
  const reopened = await open()
  await checkLanguage(reopened,'en')
  await reopened.evaluate(key => localStorage.setItem(key,'broken'),key)
  await reopened.reload()
  await checkLanguage(reopened,'zh-CN')
  await keyboard(reopened,'en')
  await keyboard(reopened,'zh-CN')
  await reopened.close()
  const disabled = await open(() => Object.defineProperty(window,'localStorage',{
    get() { throw new DOMException('Disabled','SecurityError') },
  }))
  for (const locale of ['zh-CN','en']) {
    await keyboard(disabled,locale)
    assert.equal(await disabled.locator('header small').innerText(),
      locale === 'en' ? 'Language preference cannot be saved' : '无法保存语言偏好')
    await shot(locale+'-storage',disabled)
  }
  await disabled.close()
  console.log('PASS language default, keyboard, reload, reopen, invalid and disabled storage')
}

// Separate documents with independent synthetic grants. Preserve the late
// notification interval, including any retained B DOM before its repaint.
export async function twoPages(context, url, monitor, locale, input) {
  const tabs = []
  const observe = (tab,event) => tab.evaluate(event => window.observe({event}),event)
  const sample = async (tab,id,step) => {
    const trace = await tab.evaluate(() => new Promise((resolve,reject) => {
      const timeout = setTimeout(() => reject(Error('BLOCKED: no animation callback')),5000)
      requestAnimationFrame(() => {
        clearTimeout(timeout)
        resolve({
          utc:Date.now(), values:!!document.querySelector('.book'),
          review:!!document.querySelector('[role=alert]'),
        })
      })
    }))
    console.log(JSON.stringify({id,step,locale,...trace,physicalFrames:'UNKNOWN',
      risk:step === 'before notice' && trace.values ? 'FAIL if visible at gap' : undefined}))
    return trace
  }
  async function empty(tab,id,step) {
    const trace = await sample(tab,id,step)
    assert.equal(trace.values,false)
    assert.equal(trace.review,false)
  }
  for (const id of ['A','B']) {
    const tab = await context.newPage()
    tabs.push(tab)
    monitor(tab)
    await tab.goto(url,{waitUntil:'load'})
    await keyboard(tab,locale)
    await empty(tab,id,'new page')
    await tab.evaluate(input => window.observe({event:'attested',input}),input)
    const trace = await sample(tab,id,'verified H2')
    assert.ok(trace.values && trace.review)
  }
  const [a,b] = tabs
  await observe(b,'gap')
  await observe(a,'offline')
  await empty(b,'B','before notice')
  await empty(a,'A','offline')
  await observe(b,'offline')
  await empty(b,'B','after notice')
  for (const [index,tab] of tabs.entries()) {
    const id = index === 0 ? 'A' : 'B'
    await keyboard(tab,locale === 'en' ? 'zh-CN' : 'en')
    await empty(tab,id,'switched')
    await keyboard(tab,locale)
    await tab.reload()
    await checkLanguage(tab,locale)
    await empty(tab,id,'reload')
    await tab.close()
  }
}
