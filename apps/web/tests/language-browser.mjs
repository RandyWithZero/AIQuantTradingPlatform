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

export async function navigate(page, width, shot, name, root = page, prefix = '', inspect) {
  const url = page.url()
  const toggle = root.locator('nav > button')
  const items = root.locator('#'+prefix+'sections button')
  const narrow = width <= 960
  const focused = async locator => assert.equal(await locator.evaluate(el =>
    document.activeElement === el && getComputedStyle(el).outlineStyle !== 'none'),true)
  const press = key => page.keyboard.press(key)
  // Grid callers continue directly from the button that switched language.
  if (root===page) await root.locator('.languages button').first().focus()
  if (await root.locator('.languages button').first().evaluate(el=>el===document.activeElement))
    await press('Tab')
  await focused(root.locator('.languages button').last())
  await press('Tab')
  assert.equal(await toggle.isVisible(),narrow)
  if (narrow) {
    await focused(toggle)
    assert.equal(await items.first().isVisible(),false)
    await press('Space')
    assert.equal(await toggle.getAttribute('aria-expanded'),'true')
    await press('Tab')
    await focused(items.first())
    await shot(name+'-nav-'+width)
    await press('Escape')
    await focused(toggle)
    assert.equal(await toggle.getAttribute('aria-expanded'),'false')
    assert.equal(await items.first().isVisible(),false)
    await inspect?.('escape')
  } else await focused(items.first())
  for (const [index,id] of ['market','sources','account'].entries()) {
    if (narrow) {
      await toggle.focus()
      await press('Enter')
      await press('Tab')
    } else await items.first().focus()
    const position = (index+1)%3
    for (let n=0; n<position; n++) await press('Tab')
    await focused(items.nth(position))
    await press('Enter')
    await focused(root.locator('main #'+prefix+id))
    assert.equal(await root.locator('nav [aria-current=location]').getAttribute('aria-controls'),prefix+id)
    assert.equal(await toggle.getAttribute('aria-expanded'),'false')
    assert.equal(await items.first().isVisible(),!narrow)
    assert.equal(page.url(),url)
    await inspect?.(id)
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
