import assert from 'node:assert/strict'
import {observation} from './account-cases.mjs'
import {screen} from './account-browser.mjs'
import {bounds,checkLanguage,navigate} from './language-browser.mjs'
import {messages} from './messages.mjs'
import {cleared,snapshot} from './screen.mjs'

// Stay in the target language through reload and tab replacement. No selector
// click, grant or read is allowed to repair either new document before inspection.
export async function switchGrid({context,monitor,locale,shot,verifyMarkets,requests,
  sample,harness,loaded,initialFiles,harnessFiles}) {
  const target = locale==='en'?'zh-CN':'en'
  const entries = {sample:null,harness:'P1',synthetic:'H2',auditor:'P2',paired:'H2','paired-unproven':null}
  const captures = new Set()
  for (const [entry,fixture] of Object.entries(entries)) {
    const pair = entry.startsWith('paired')
    const roots = pair ? ['#app','#app-peer'] : ['#app']
    const url = entry==='sample'?sample:entry==='harness'?harness:harness+'#'+entry
    const expectedFiles = entry==='sample'?initialFiles:harnessFiles
    for (const width of [1280,360,320]) for (const owner of roots) {
      const prefix = owner==='#app'?'':'peer-'
      const name = 'to-'+target+'-'+entry+'-'+(prefix?'B':'A')
      let tab, baseline
      async function load(reload=false) {
        const start = loaded.length, before = requests()
        if (reload) await tab.reload({waitUntil:'load'})
        else {
          tab = await context.newPage()
          monitor(tab)
          await tab.setViewportSize({width,height:1000})
          await tab.goto(url,{waitUntil:'load'})
        }
        assert.equal(tab.url(),url)
        assert.deepEqual(loaded.slice(start).sort(),[...expectedFiles].sort())
        baseline = before+expectedFiles.length
        assert.equal(requests(),baseline)
      }
      async function select(lang) {
        const button = tab.locator(owner+' .languages button[lang="'+lang+'"]')
        await button.focus()
        await tab.keyboard.press(lang==='en'?'Enter':'Space')
        assert.ok(await button.evaluate(el=>document.activeElement===el && getComputedStyle(el).outlineStyle!=='none'))
      }
      async function verify(phase) {
        const fresh = phase==='reload' || phase==='reopen'
        const lang = phase==='before'?locale:target
        const id = name+'-'+phase+'-'+width
        assert.equal(tab.url(),url)
        assert.deepEqual(await tab.evaluate(()=>Object.entries(localStorage)),[['quantlab.language',lang]])
        assert.equal(await tab.locator('header').count(),roots.length)
        const report = pair && await tab.evaluate(()=>window.observe({event:'inspect'}))
        for (const selector of roots) {
          const root = tab.locator(selector), peer = selector==='#app-peer'
          await checkLanguage(tab,lang,root,peer?'peer-':'')
          assert.ok(await root.locator('header strong').isVisible())
          assert.equal(await root.locator('header strong').innerText(),'QuantLab')
          const open = phase==='nav' && selector===owner
          assert.equal(await root.locator('nav > button').getAttribute('aria-expanded'),String(open))
          assert.equal(await root.locator('nav > div').isVisible(),width>960 || open)
          assert.deepEqual(await root.locator('.signals dd').allTextContents(),Array(6).fill(messages(lang)('Unknown')))
          await verifyMarkets(root,id+selector,lang)
          const view = await screen(tab,selector)
          if (fresh || !fixture) cleared(id,lang,'No snapshot',view)
          else {
            snapshot(fixture,lang,view,entry==='harness'?'Snapshot age unknown':undefined)
            assert.ok(await root.locator('.book').isVisible())
            if (fixture==='H2') assert.ok(await root.getByRole('alert').isVisible())
          }
          if (pair) {
            const read = !fresh && !!fixture
            assert.equal(report.paired,!!fixture)
            assert.deepEqual(report[peer?'B':'A'],{
              commits:fresh?1:2+Number(lang===target)+2*Number(read),
              k:read?41:40,starts:Number(read),checks:Number(read),deletes:read?[true]:[],
              binding:read?{epoch:1,request:1,ticket:1,k:41}:null,
            },id+selector)
            if (selector!==owner || fresh) {
              assert.equal(await root.locator('nav [aria-current]').getAttribute('aria-controls'),(peer?'peer-':'')+'account')
            }
          }
        }
        assert.equal(requests(),baseline,id)
      }
      async function capture(key,phase) {
        await verify(phase)
        await bounds(tab,width)
        assert.ok(!captures.has(key),key)
        const png = await shot(key,tab)
        assert.equal(png.subarray(0,8).toString('hex'),'89504e470d0a1a0a',key)
        assert.equal(png.readUInt32BE(16),width,key)
        assert.ok(png.readUInt32BE(20)>=1000,key)
        assert.equal(requests(),baseline,key)
        captures.add(key)
        console.log(JSON.stringify({file:locale+'-'+key+'.png',bytes:png.length,physical:'BLOCKED'}))
      }
      await load()
      await select(locale)
      if (pair) {
        for (const name of ['A','B']) {
          const report = await tab.evaluate(name=>window.observe({event:'read',name}),name)
          assert.equal(report.accepted,!!fixture)
        }
      } else if (fixture) {
        await tab.evaluate(args=>window.observe(args),
          {event:entry==='harness'?'read':'attested',input:observation(fixture)})
      }
      await verify('before')
      await select(target)
      await capture(name+'-switched-'+width,'switched')
      await navigate(tab,width,key=>capture(key,'nav'),name,tab.locator(owner),prefix,verify)
      await load(true)
      await capture(name+'-reload-'+width,'reload')
      await tab.close()
      await load()
      await capture(name+'-reopen-'+width,'reopen')
      await tab.close()
    }
  }
  // Eight entry/root combinations, each with three states and two extra open menus.
  assert.equal(captures.size,8*(3*3+2))
}
