import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {lstatSync,readdirSync,readFileSync,writeFileSync} from 'node:fs'
import {join} from 'node:path'
import {observation} from './account-cases.mjs'
import {screen} from './account-browser.mjs'
import {bounds,checkLanguage,focused,navigate} from './language-browser.mjs'
import {messages} from './messages.mjs'
import {cleared,snapshot} from './screen.mjs'

// Fixed inventory, independent of the scenario loop, capture keys and writer.
export function gridEvidence(out) {
  const plan = []
  for (const direction of ['zh-CN-to-en','en-to-zh-CN']) {
    for (const entry of ['sample','harness','synthetic','auditor','paired','paired-unproven']) {
      for (const width of [1280,360,320]) {
        for (const root of ['paired','paired-unproven'].includes(entry)?['A','B']:['A']) {
          const phases = width===1280 ? ['switched','reload','reopen'] : ['switched','nav','reload','reopen']
          for (const phase of phases)
            plan.push({file:[direction,entry,root,phase,width].join('-')+'.png',phase,width})
        }
      }
    }
  }
  const files = plan.map(item=>item.file).sort()
  assert.equal(new Set(files).size,176)
  const disk = ()=>readdirSync(out).filter(file=>file.includes('-to-') && file.endsWith('.png')).sort()
  assert.deepEqual(disk(),[])
  const digest = data=>createHash('sha256').update(data).digest('hex')
  // Locked from the original 48-row inventory, sorted by ASCII filename.
  assert.equal(digest(files.join('|')),'3d6b8bf8b2b79b1182aa1b48b830e39deaecff620827feb3bb73acefe2271070')
  const hashes = new Map()
  function read(file) {
    const path = join(out,file)
    assert.ok(lstatSync(path).isFile(),file)
    const data = readFileSync(path)
    assert.equal(digest(data),hashes.get(file),file)
    return data
  }
  return {
    async record(tab,file,phase,width,png) {
      assert.deepEqual({file,phase,width},plan[hashes.size])
      assert.ok(!hashes.has(file),file)
      hashes.set(file,digest(png))
      writeFileSync(join(out,file),png,{flag:'wx'})
      const data = read(file)
      const dimensions = await tab.evaluate(async encoded=>{
        const bytes = Uint8Array.from(atob(encoded),c=>c.charCodeAt(0))
        const image = await createImageBitmap(new Blob([bytes],{type:'image/png'}))
        try { return [image.width,image.height] } finally { image.close() }
      },data.toString('base64'))
      assert.deepEqual(dimensions,[width,png.readUInt32BE(20)],file)
      return hashes.get(file)
    },
    finish() {
      assert.deepEqual([...hashes.keys()].sort(),files)
      assert.deepEqual(disk(),files)
      for (const file of files) read(file)
    },
  }
}

// Stay in the target language through reload and tab replacement. No selector
// click, grant or read is allowed to repair either new document before inspection.
export async function switchGrid({context,monitor,locale,evidence,verifyMarkets,requests,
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
      let tab, baseline, documentStart, generation = 0
      async function load(reload=false) {
        const start = loaded.length, before = requests()
        assert.equal(reload,generation===1)
        if (reload) await tab.reload({waitUntil:'load'})
        else {
          if (generation) assert.ok(tab.isClosed())
          tab = await context.newPage()
          monitor(tab)
          await tab.setViewportSize({width,height:1000})
          await tab.goto(url,{waitUntil:'load'})
        }
        assert.equal(tab.url(),url)
        for (const selector of roots) {
          const selected = tab.locator(selector+' nav [aria-current=location]')
          assert.equal(await selected.getAttribute('aria-controls'),selector==='#app'?'account':'peer-account')
        }
        const stamp = await tab.evaluate(()=>performance.timeOrigin)
        if (generation) assert.ok(stamp>documentStart)
        documentStart = stamp
        generation++
        assert.deepEqual(loaded.slice(start).sort(),[...expectedFiles].sort())
        baseline = before+expectedFiles.length
        assert.equal(requests(),baseline)
      }
      const language = lang=>tab.locator(owner+' .languages button[lang="'+lang+'"]')
      async function select(lang) {
        if (lang===locale) {
          assert.ok(await tab.evaluate(()=>document.activeElement===document.body))
          const path = ['.languages button[lang=zh-CN]','.languages button[lang=en]']
          if (prefix) {
            const nav = width<=960 ? ['nav > button'] :
              ['account','market','sources'].map(id=>'nav [aria-controls="'+id+'"]')
            for (const selector of [...path,...nav]) {
              await tab.keyboard.press('Tab')
              await focused(tab.locator('#app '+selector))
            }
          }
          await tab.keyboard.press('Tab')
          await focused(language('zh-CN'))
          if (lang==='en') await tab.keyboard.press('Tab')
        } else {
          await focused(language(locale))
          await tab.keyboard.press(lang==='en'?'Tab':'Shift+Tab')
        }
        await focused(language(lang))
        await tab.keyboard.press(lang==='en'?'Enter':'Space')
        await focused(language(lang))
      }
      async function verify(phase,current='account') {
        const fresh = phase==='reload' || phase==='reopen'
        const lang = phase==='before'?locale:target
        const id = name+'-'+phase+'-'+width
        assert.equal(tab.url(),url)
        assert.deepEqual(await tab.evaluate(()=>Object.entries(localStorage)),[['quantlab.language',lang]])
        assert.equal(await tab.locator('header').count(),roots.length)
        if (fresh || !fixture) {
          const body = await screen(tab)
          cleared(id,lang,'No snapshot',body)
          if (phase==='reload') {
            // Only change the text projection, as for two adjacent out-of-root blocks.
            const leak = {...body,text:body.text+['960.00','USD'].join('')}
            assert.throws(()=>cleared(id,lang,'No snapshot',leak),{code:'ERR_ASSERTION',operator:'doesNotMatch'})
          }
        }
        const report = pair && await tab.evaluate(()=>window.observe({event:'inspect'}))
        for (const selector of roots) {
          const root = tab.locator(selector), peer = selector==='#app-peer'
          await checkLanguage(tab,lang,root,peer?'peer-':'')
          assert.ok(await root.locator('header strong').isVisible())
          assert.equal(await root.locator('header strong').innerText(),'QuantLab')
          const open = (phase==='nav' || phase==='open') && selector===owner
          const key = (peer?'peer-':'')+(selector===owner?current:'account')
          assert.equal(await root.locator('nav [aria-current]').getAttribute('aria-controls'),key)
          assert.equal(await root.locator('nav > div').getAttribute('id'),(peer?'peer-':'')+'sections')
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
          }
        }
        assert.equal(requests(),baseline,id)
      }
      async function capture(key,phase) {
        const step = {switched:1,nav:1,reload:2,reopen:3}[phase]
        assert.equal(generation,step)
        assert.equal(key,name+'-'+phase+'-'+width)
        await verify(phase)
        await bounds(tab,width)
        const marker = await tab.evaluate(()=>[performance.timeOrigin,performance.getEntriesByType('navigation')[0].type])
        assert.deepEqual(marker,[documentStart,phase==='reload'?'reload':'navigate'])
        if (phase==='switched') await focused(language(target))
        if (phase==='nav') await focused(tab.locator(owner+' nav > div button').first())
        assert.ok(!captures.has(key),key)
        const png = await tab.screenshot({fullPage:true})
        if (phase==='switched') await focused(language(target))
        assert.equal(png.subarray(0,8).toString('hex'),'89504e470d0a1a0a',key)
        assert.equal(png.readUInt32BE(16),width,key)
        assert.ok(png.readUInt32BE(20)>=1000,key)
        const file = locale+'-'+key+'.png'
        const sha256 = await evidence.record(tab,file,phase,width,png)
        assert.equal(await tab.evaluate(()=>performance.timeOrigin),documentStart)
        await verify(phase)
        if (phase==='switched') {
          // Project a jump to the other button without moving real keyboard focus.
          const check = lang=>assert.equal(lang,target)
          check(await tab.evaluate(()=>document.activeElement.lang))
          const jump = await language(locale).getAttribute('lang')
          assert.equal(jump,locale)
          assert.throws(()=>check(jump),{code:'ERR_ASSERTION'})
          await focused(language(target))
        }
        captures.add(key)
        console.log(JSON.stringify({file,phase,generation,marker,sha256,bytes:png.length,physical:'BLOCKED'}))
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
      await navigate(tab,width,key=>capture(key,'nav'),name,tab.locator(owner),prefix,verify,target)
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
