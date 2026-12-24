import assert from 'node:assert/strict'
import {snapshot,cleared} from './screen.mjs'
import {checkRows} from './s07-evidence.mjs'

const names = ['A','B']
const labels = {N:'No snapshot',I:'Stale · Read interrupted',D:'Read denied'}

// Sample both roots in the dispatch task, before any later notice or new read.
function dispatch({event,name,locale}) {
  const roots = {A:document.getElementById('app'),B:document.getElementById('app-peer')}
  let action = event
  if (event==='freeze' || event==='resume') {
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
  const report = window.observe({event:action,name})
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

export async function checkPaired(page,sample,harness,initial,requests) {
  await scenario('unproven','A')
  for (const first of names) {
    await scenario('freeze',first)
    for (const early of ['offline','revoke']) for (const late of ['offline','revoke'])
      await scenario(early,first,late)
  }

  async function scenario(mode,first,late) {
    const second = first==='A'?'B':'A'
    // Force a fresh document even when only the hash would change.
    await page.goto(sample,{waitUntil:'load'})
    await page.goto(harness+(mode==='unproven'?'#paired-unproven':'#paired'),{waitUntil:'load'})
    const baseline = requests(), id = [initial,mode,first,late].join('/')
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
    await check('inspect')
    if (mode==='unproven') {
      for (const n of names) await check('read',n,false)
      return
    }
    await read(first)
    await read(second)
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
