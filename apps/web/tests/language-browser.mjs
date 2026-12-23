import assert from 'node:assert/strict'

const names = {'zh-CN':'简体中文',en:'English'}
const key = 'quantlab.language'

export async function checkLanguage(page, locale) {
  assert.equal(await page.locator('html').getAttribute('lang'),locale)
  assert.equal(await page.title(),locale === 'en' ? 'QuantLab · Offline account sample' : 'QuantLab · 离线账户样例')
  const group = page.getByRole('group',{name:locale === 'en' ? 'Language' : '语言',exact:true})
  assert.equal(await group.count(),1)
  for (const [lang,name] of Object.entries(names)) {
    const button = group.getByRole('button',{name,exact:true,pressed:lang === locale})
    assert.ok(await button.isVisible())
    assert.equal(await button.getAttribute('type'),'button')
    assert.equal(await button.getAttribute('lang'),lang)
  }
  assert.equal(await page.locator('a,button:not(.languages > button),[role=button],form,input,select,textarea,[contenteditable]').count(),0)
  assert.equal(await page.locator('a,button,[role=button],form,input,select,textarea,[contenteditable]').count(),2)
}

export async function keyboard(page, locale) {
  const target = page.getByRole('button',{name:names[locale],exact:true})
  await target.focus()
  await page.keyboard.press(locale === 'en' ? 'Enter' : 'Space')
  assert.equal(await target.evaluate(el => el === document.activeElement && getComputedStyle(el).outlineStyle !== 'none'),true)
  await checkLanguage(page,locale)
}

export async function roundTrip(page, locale, requests) {
  const before = requests()
  const other = locale === 'en' ? 'zh-CN' : 'en'
  const values = () => page.locator('.cash dd,.position dd').allTextContents()
  const original = await values()
  await keyboard(page,other)
  const changed = await values()
  assert.deepEqual(changed.slice(0,5),original.slice(0,5))
  if (original.length) {
    assert.equal(changed[5].split(' ')[0],original[5].split(' ')[0])
    assert.equal(changed[6],original[6])
  }
  await keyboard(page,locale)
  assert.deepEqual(await values(),original)
  assert.equal(requests(),before,'switch generated a request')
  assert.deepEqual(await page.evaluate(() => Object.entries(localStorage)),[[key,locale]])
}

export async function layout(page, locale, shot, name, verify) {
  const previous = page.viewportSize()
  for (const width of [1280,360,320]) {
    await page.setViewportSize({width,height:1000})
    await verify()
    await checkLanguage(page,locale)
    const problems = await page.evaluate(() => {
      const bad = []
      for (const el of document.querySelectorAll('button,h1,h2,h3,article,dt,dd,p,small,footer,aside,span')) {
        const rect = el.getBoundingClientRect()
        if (!rect.width || !rect.height) continue
        if (rect.left < 0 || rect.right > innerWidth || el.scrollWidth > el.clientWidth+1 ||
            el.scrollHeight > el.clientHeight+1) bad.push(el.outerHTML)
      }
      return bad
    })
    assert.deepEqual(problems,[])
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth),width)
    await shot(name+'-'+width)
  }
  await page.setViewportSize(previous)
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
  await sample(b,'B','before notice')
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
