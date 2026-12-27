import assert from 'node:assert/strict'
import {messages} from './messages.mjs'
import {snapshot,cleared} from './screen.mjs'
import {checkRows} from './s07-evidence.mjs'

const names = ['A','B']
const labels = {N:'No snapshot',I:'Stale · Read interrupted',D:'Read denied'}

// Sample both roots in the dispatch task, before any later notice or new read.
function dispatch({event,name,locale}) {
  const restoring = event==='restoreVisibility'
  if (restoring) {
    if (!Object.hasOwn(document,'visibilityState') || document.visibilityState!=='hidden')
      throw Error('Missing hidden input')
    delete document.visibilityState
    if (document.visibilityState!=='visible') throw Error('Expected visible document')
  }
  const roots = {A:document.getElementById('app'),B:document.getElementById('app-peer')}
  let action = restoring ? 'inspect' : event
  if (event==='freeze' || event==='resume' || event==='visibilitychange') {
    document.dispatchEvent(new Event(event))
    action = 'inspect'
  } else if (event==='switch') {
    roots[name].querySelector('.languages button[lang="'+locale+'"]').click()
    action = 'inspect'
  } else if (event==='navigate') {
    const target = roots[name].querySelector('h2')
    roots[name].querySelector('nav [aria-controls="'+target.id+'"]').click()
    if (document.activeElement!==target) throw Error('Focus escaped root '+name)
    action = 'inspect'
  }
  const observed = window.observe({event:action,name})
  // Capture the fixture's live deletion arrays before yielding to the page.
  const report = restoring ? structuredClone(observed) : observed
  const views = Object.values(roots).map(root=>{
    const all = selector=>[...root.querySelectorAll(selector)]
    for (const el of all('[aria-controls],[aria-labelledby]')) {
      const id = el.getAttribute('aria-controls') || el.getAttribute('aria-labelledby')
      if (!root.contains(document.getElementById(id))) throw Error('Cross-root reference '+id)
    }
    for (const el of all('.book,[role=alert]')) {
      const rect = el.getBoundingClientRect()
      if (!rect.width || !rect.height || getComputedStyle(el).visibility!=='visible')
        throw Error('Missing layout for '+root.id)
    }
    return {
      locale:root.querySelector('.languages [aria-pressed=true]').lang,
      text:root.textContent, status:root.querySelector('[role=status]').textContent,
      books:all('.book').map(el=>el.getAttribute('aria-label')),values:all('.book').length,
      fields:all('.cash > div,.position > div').map(el=>
        [el.querySelector('dt').textContent,el.querySelector('dd').textContent]),
      alerts:all('[role=alert]').map(el=>el.textContent),
      rows:all('article').map(row=>[row.getAttribute('aria-label'),row.querySelector('small').innerText,
        ...[...row.querySelectorAll(':scope > span')].map(el=>el.lastChild.textContent)]),
    }
  })
  return {report,views,lang:document.documentElement.lang}
}

// Exercise the actual handlers. Derive the heading independently of the
// button's ARIA reference, including when only the focus call is misrouted.
async function navigation(page,locale,width,inspect) {
  const t = messages(locale), narrow = width<=960
  const sections = [['market','Market evidence'],['account','Account snapshot'],['sources','Unconnected sources']]
  for (const name of names) {
    const root = name==='A'?'#app':'#app-peer', peer = name==='A'?'#app-peer':'#app'
    const prefix = name==='A'?'':'peer-'
    const toggle = page.locator(root+' nav > button')
    assert.equal(await toggle.isVisible(),narrow)
    assert.equal(await toggle.getAttribute('aria-controls'),prefix+'sections')
    assert.equal(await toggle.textContent(),t('Page sections'))
    async function menu(open) {
      assert.equal(await toggle.getAttribute('aria-expanded'),String(open))
      assert.equal(await page.locator(root+' nav > div').isVisible(),!narrow || open)
      assert.equal(await page.locator(peer+' nav > button').getAttribute('aria-expanded'),'false')
      assert.equal(await page.locator(peer+' nav > div').isVisible(),!narrow)
    }
    for (const [key,title] of sections) for (const phase of ['normal','redirect','retry']) {
      const divert = phase==='redirect'
      const id = prefix+key, opposite = (name==='A'?'peer-':'')+key
      await menu(false)
      if (narrow) {
        await toggle.evaluate(el=>el.click())
        await menu(true)
      }
      const button = page.locator(root+' nav [aria-controls="'+id+'"]')
      assert.ok(await button.isVisible())
      assert.equal(await button.textContent(),t(title))
      const heading = key==='account'?'h1':'h2'
      assert.equal(await page.locator(root+' main '+heading+'#'+id).textContent(),t(title))
      const focus = await page.evaluate(({root,peer,id,opposite,divert})=>{
        const local = document.querySelector(root), other = document.querySelector(peer)
        const target = local.querySelector('main #'+id), wrong = other.querySelector('main #'+opposite)
        const item = local.querySelector('nav [aria-controls="'+id+'"]')
        item.focus()
        if (document.activeElement!==item) throw Error('Button unavailable '+id)
        // Change only this heading's focus destination for one click.
        const original = target.focus
        const own = Object.getOwnPropertyDescriptor(target,'focus')
        let redirects = 0, actual
        if (divert) target.focus = options=>{
          redirects++
          wrong.focus(options)
        }
        try {
          item.click()
          actual = document.activeElement
        } finally {
          if (divert && own) Object.defineProperty(target,'focus',own)
          else if (divert) delete target.focus
        }
        return {id:actual.id,local:actual===target && local.contains(actual),peer:actual===wrong,
          redirects,restored:target.focus===original}
      },{root,peer,id,opposite,divert})
      assert.equal(await button.getAttribute('aria-current'),'location')
      assert.equal(await button.getAttribute('aria-controls'),id)
      assert.deepEqual(focus,{id:divert?opposite:id,local:!divert,peer:divert,
        redirects:divert?1:0,restored:true},locale+' '+width+' '+id+' '+phase)
      await menu(false)
      assert.equal(await page.evaluate(()=>document.activeElement.id),focus.id)
      await inspect()
      console.log(JSON.stringify({locale,width,name,key,phase,divert,expected:id,focus,physical:'BLOCKED'}))
    }
  }
}

export async function checkPaired(page,sample,harness,initial,requests) {
  await scenario('unproven','A')
  await scenario('hiddenAtMount','A')
  await scenario('hiddenAtMount','B')
  for (const first of names) {
    await scenario('freeze',first)
    for (const early of ['offline','revoke']) for (const late of ['offline','revoke'])
      await scenario(early,first,late)
  }

  const previous = page.viewportSize()
  try {
    for (const width of [1280,360,320]) {
      await page.setViewportSize({width,height:1000})
      await scenario('navigation','A',undefined,width)
    }
  } finally {
    await page.setViewportSize(previous)
  }

  async function scenario(mode,first,late,width) {
    const second = first==='A'?'B':'A'
    // Force a fresh document even when only the hash would change.
    await page.goto(sample,{waitUntil:'load'})
    const hidden = mode==='hiddenAtMount'
    await page.goto(harness+(hidden?'#paired-hidden':mode==='unproven'?'#paired-unproven':'#paired'),{waitUntil:'load'})
    const baseline = requests(), id = [initial,mode,first,late??width].join('/')
    const commits = {A:1,B:1}, reads = {A:0,B:0}, state = {A:'N',B:'N'}
    let locale = initial
    function both(value) {
      for (const n of names) {
        commits[n]++
        if (value) state[n] = value
      }
    }
    async function check(event,name,accepted) {
      const {report,views,lang} = await page.evaluate(dispatch,{event,name,locale})
      assert.equal(lang,locale,id)
      assert.equal(report.paired,mode!=='unproven',id)
      assert.equal(report.accepted,accepted,id)
      const rows = {}
      for (const [index,n] of names.entries()) {
        const view = views[index], count = reads[n], shown = state[n]==='H'
        const ticket = {epoch:count,request:count,ticket:count,k:40+count}
        assert.equal(view.locale,locale,id)
        assert.deepEqual(report[n],{commits:commits[n],binding:shown?ticket:null,
          k:40+count,starts:count,checks:count,deletes:Array(count).fill(true)},id)
        if (shown) snapshot('H2',locale,view)
        else cleared(id,locale,labels[state[n]],view)
        rows[n] = shown?'H2':'empty'
        console.log(JSON.stringify({id,event,name,n,locale,...report[n],status:view.status,
          values:view.values,warnings:view.alerts.length,physical:'BLOCKED'}))
      }
      checkRows(views,rows)
      assert.equal(requests(),baseline,id)
    }
    async function read(n) {
      commits[n]+=2
      reads[n]++
      state[n]='H'
      await check('read',n,true)
    }
    if (hidden) {
      both('I')
      await check('inspect')
      for (const n of names) await check('read',n,false)
      locale = initial==='en'?'zh-CN':'en'
      await page.locator('#app .languages button[lang="'+locale+'"]').click()
      both()
      await check('inspect')
      // Sample in the same task as restoration, then again in a separate call.
      await check('restoreVisibility')
      // Probe both roots before any lifecycle event, alternating which is probed first.
      await check('inspect')
      for (const n of [first,second]) await check('read',n,false)
      await check('resume') // No freeze. A visible property alone cannot reopen either reader.
      for (const n of names) await check('read',n,false)
      both('I')
      await check('visibilitychange')
      await read(first)
      await read(second)
      locale = initial
      await page.locator('#app-peer .languages button[lang="'+locale+'"]').click()
      both()
      await check('inspect')
      return
    }
    await check('inspect')
    if (mode==='unproven') {
      for (const n of names) await check('read',n,false)
      return
    }
    await read(first)
    await read(second)
    if (mode==='navigation') return navigation(page,locale,width,()=>check('inspect'))
    for (const n of names) {
      await check('navigate',n)
      locale = locale==='en'?'zh-CN':'en'
      both()
      await check('switch',n)
    }
    both('I')
    if (mode==='freeze') {
      await check('freeze')
      for (const n of names) await check('read',n,false)
      both('I')
      await check('close')
    } else {
      if (mode==='revoke') state[first]='D'
      await check(mode,first)
      for (const n of names) await check('read',n,false)
      commits[second]++
      state[second] = late==='revoke'?'D':'I'
      await check(late,second)
    }
    both('N')
    await check('rebuild')
    if (mode==='freeze') {
      for (const n of names) await check('read',n,false)
      both('I')
      await check('resume')
    }
    await read(second)
    await read(first)
  }
}
