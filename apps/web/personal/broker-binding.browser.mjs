// Each real stage runs against the same paused database, with a service restart between stages.
import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {existsSync,readFileSync} from 'node:fs'
import {isDeepStrictEqual} from 'node:util'
import {readState} from './state.mjs'
import {reportPanel} from './broker-reports.browser.mjs'

// Independent of the desk encoder. Never log IDs, payloads or proofs.
function proof(request,nonce,body) {
  return createHash('sha256').update('binding-v1\0').update(nonce).update('\0')
    .update(request.method()).update('\0/api/broker-binding\0')
    .update(request.postDataBuffer() ?? Buffer.alloc(0)).update('\0').update(body).digest('hex')
}

export async function exerciseBinding(page,origin,source,stage) {
  const synthetic = source === 'SYNTHETIC'
  const endpoint = origin+'/api/broker-binding'
  const traffic = [], faults = []
  const nonces = new Set()
  const forwarded = {GET:0,POST:0}, intercepted = {GET:0,POST:0}
  let expected, reply, packet, replay, reportReads = 0
  page.on('pageerror',() => faults.push('script'))
  await page.addInitScript(() => {
    const send = window.fetch
    window.fetch = (url,options) => {
      if (url === '/api/broker-binding' && (options.credentials !== 'omit' ||
          options.mode !== 'same-origin' || options.cache !== 'no-store' || options.redirect !== 'error'))
        throw Error('scope')
      return send(url,options)
    }
    const digest = crypto.subtle.digest.bind(crypto.subtle)
    crypto.subtle.digest = async (algorithm,input) => {
      const hash = await digest(algorithm,input)
      if (!window.delayBinding || new TextDecoder().decode(input.slice(0,11)) !== 'binding-v1\0') return hash
      window.delayBinding = false
      return new Promise(resolve => {
        window.releaseBinding = () => resolve(hash)
      })
    }
  })
  await page.route('**/*',async route => {
    const r = route.request()
    if (r.method() === 'GET' && r.postData() === null) {
      if (['/','/app.js','/app.css','/api/state'].some(path => r.url() === origin+path))
        return route.continue()
      if (r.url() === origin+'/api/broker-reports' && stage === 'SAVE' && ++reportReads === 1)
        return route.continue()
    }
    if (r.url() === endpoint && expected !== undefined) {
      const headers = await r.allHeaders()
      const nonce = headers['x-binding-request']
      if (/^[0-9a-f]{32}$/.test(nonce) && !nonces.has(nonce) && !headers.cookie && !headers.authorization && !headers['proxy-authorization'] &&
          (expected === null ? r.method() === 'GET' && r.postData() === null :
            r.method() === 'POST' && isDeepStrictEqual(r.postDataJSON(),expected))) {
        traffic.push(expected?.action ?? 'GET')
        expected = undefined
        nonces.add(nonce)
        if (!synthetic && !replay) {
          forwarded[r.method()]++
          return route.continue()
        }
        intercepted[r.method()]++
        if (replay) return route.fulfill({status:200,contentType:'application/json',...replay})
        if (reply.status !== 200) return route.fulfill(reply)
        // Even malformed business views get a valid proof, so validation is exercised.
        const body = Buffer.from(JSON.stringify(reply.json,null,2))
        return route.fulfill({status:200,contentType:'application/json',body,
          headers:{'X-Binding-Proof':proof(r,nonce,body)}})
      }
    }
    faults.push('unexpected request')
    return route.abort()
  })
  const poll = () => page.waitForResponse(r => r.url() === origin+'/api/state')
  const [first] = await Promise.all([poll(),page.goto(origin)])
  const initial = readState(await first.json())
  assert.equal(initial.status,'PAUSED')
  const settings = page.locator('#broker-settings')
  const account = page.locator('#broker-account')
  const status = account.getByRole('status')
  const button = name => settings.getByRole('button',{name,exact:true})
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  const open = () => button('券商账户').click()
  const verify = () => button('核实绑定状态').click()
  async function step(command,click,code = 200) {
    expected = command
    const [response] = await Promise.all([page.waitForResponse(r => r.url() === endpoint),click()])
    assert.equal(response.status(),code)
    assert.ok(expected === undefined)
    assert.deepEqual(faults,[])
    const body = await response.body()
    const received = await response.headerValue('x-binding-proof')
    if (code === 200) {
      const r = response.request()
      const nonce = await r.headerValue('x-binding-request')
      assert.ok(nonces.has(nonce))
      assert.equal(received === proof(r,nonce,body),!replay)
      packet = {body,proof:received}
    }
    console.log('binding',source,stage || '',traffic.at(-1),code,synthetic || replay ? 'intercepted' : 'service')
    return JSON.parse(body)
  }
  async function state(text,en = false) {
    await status.filter({hasText:text}).waitFor()
    assert.equal(await status.textContent(),text)
    await account.getByText(en ? 'No real broker connected · Broker trading disabled' :
      '真实券商未连接 · 券商交易禁用',{exact:true}).waitFor()
    assert.equal(await settings.locator('input,textarea,select,[contenteditable]').count(),0)
    assert.ok(await settings.evaluate(el => el.scrollWidth <= el.clientWidth))
    console.log('DOM',text)
  }
  async function visit() {
    if (page.viewportSize().width === 320) await page.locator('.section-toggle').click()
    await page.getByRole('link',{name:'设置',exact:true}).click()
    assert.ok(await settings.locator('h2').evaluate(n => document.activeElement === n))
  }
  const empty = '未绑定模拟账户'
  if (synthetic) {
    await visit()
    const scope = {sources:['IBKR','TIGER'],synthetic:true,connected:false,trading_enabled:false,
      allow_options:false,live_enabled:false}
    const saved = {...scope,state:'SIMULATED',source:'IBKR',saved:true,binding_id:'1'.repeat(32),
      option_id:'IBKR-DEMO-1',label:'•••• 0101'}
    const unbound = {...scope,state:'UNBOUND',saved:false}
    reply = {status:200,json:unbound}
    await step(null,open)
    await state(empty)
    async function failure(code,json,message,command = null,click = verify) {
      reply = {status:code,json}
      await step(command,click,code)
      await account.getByRole('alert').filter({hasText:message}).waitFor()
      assert.equal(await account.getByRole('alert').textContent(),message)
      assert.doesNotMatch(await account.textContent(),/已保存模拟绑定|0101|secret/)
      assert.equal(await account.locator('button').count(),1)
      console.log('cleared',message)
    }
    await failure(503,{error:'AUTHORIZATION_FAILED'},'模拟授权失败，请核实绑定状态。',
      {action:'authorize',source:'IBKR'},() => button('模拟授权 · IBKR').click())
    await language('en')
    assert.equal(await account.getByRole('alert').textContent(),'Simulated authorization failed. Check the binding status.')
    await language('zh-CN')
    reply = {status:200,json:saved}
    await step(null,verify)
    await state('已保存模拟绑定 · IBKR · •••• 0101')
    await failure(503,{error:'BINDING_UNCONFIRMED'},'无法核实保存结果，请检查本地设置文件后重启服务。')
    for (const patch of [{saved:false},{connected:true},{label:'secret'}])
      await failure(200,{...saved,...patch},'绑定状态未知，请先核实，勿重复提交。')
    await failure(409,{error:'STALE_FLOW'},'流程已失效或选择已变更，请核实绑定状态。')
    reply = {status:200,json:saved}
    await page.evaluate(() => {window.delayBinding = true})
    await step(null,verify)
    await page.waitForFunction(() => !!window.releaseBinding)
    await open() // Close this instance after the response arrived but before verification resolved.
    reply = {status:200,json:unbound}
    await step(null,open)
    await state(empty)
    await page.evaluate(() => window.releaseBinding())
    await poll()
    await state(empty)
    assert.equal(traffic.length,10)
  } else {
    const zh = source === 'IBKR' ? 'IBKR' : '老虎证券（TIGER）'
    const en = source === 'IBKR' ? 'IBKR' : 'Tiger Brokers (TIGER)'
    const label = source === 'IBKR' ? '•••• 0102' : '•••• 0201'
    const saved = '已保存模拟绑定 · '+zh+' · '+label
    const assertSaved = result => {
      assert.ok(result.state === 'SIMULATED' && result.saved === true &&
        result.source === source && result.label === label && !!result.binding_id)
    }
    if (stage === 'REPLAY') {
      // Audit regression. All writes reach the real service except the replayed confirmations.
      const config = '/work/demo.sqlite3.binding.json'
      await visit()
      await step(null,open)
      await state(empty)
      const flows = new Set()
      const choose = async () => {
        const a = await step({action:'authorize',source},() => button('模拟授权 · '+zh).click())
        await state(zh+' · 选择模拟账户')
        const {option_id} = a.choices.find(row => row.label === label)
        const s = await step({action:'select',source,flow_id:a.flow_id,option_id},() => button(label).click())
        flows.add(a.flow_id)
        flows.add(s.flow_id)
        await state('保存前请核对模拟账户 · '+zh+' · '+label)
        return {action:'confirm',source,flow_id:s.flow_id,option_id}
      }
      const confirm = () => button('确认模拟绑定').click()
      const first = await choose()
      const result = await step(first,confirm)
      assertSaved(result)
      await state(saved)
      const oldConfirm = packet
      assert.ok(isDeepStrictEqual(JSON.parse(readFileSync(config)),{version:1,source,option_id:first.option_id}))
      assertSaved(await step(null,verify))
      const oldGet = packet
      await state(saved)
      assert.ok(oldGet.body.equals(oldConfirm.body) && oldGet.proof !== oldConfirm.proof)
      await step({action:'unlink',source,binding_id:result.binding_id},() => button('解除模拟绑定').click())
      await state(empty)
      assert.ok(!existsSync(config))
      const second = await choose()
      const pending = packet
      assert.ok(flows.size === 4 && first.option_id === second.option_id)
      console.log('same account, four unique flows, first save and removal verified')
      async function reject(command,click,old,withProof) {
        replay = {body:old.body,headers:withProof ? {'X-Binding-Proof':old.proof} : {}}
        await step(command,click)
        replay = null
        assert.ok(packet.body.equals(old.body) && packet.proof === (withProof ? old.proof : null))
        const alert = account.getByRole('alert')
        await alert.waitFor()
        const warning = await alert.textContent()
        assert.equal(warning,'绑定状态未知，请先核实，勿重复提交。')
        assert.equal(await status.textContent(),'')
        assert.deepEqual(await account.locator('button').allTextContents(),['核实绑定状态'])
        assert.ok(!(await account.textContent()).includes(label) && !existsSync(config))
        console.log('DOM',command?.action ?? 'GET',withProof ? 'old proof' : 'missing proof',
          warning,'manual check only, identical old body, forwarded=0, settings absent')
      }
      let lastRead
      for (const withProof of [false,true]) {
        await reject(second,confirm,oldConfirm,withProof)
        await reject(null,verify,oldGet,withProof)
        // Only an explicit, fresh read may restore the still-unconsumed choice.
        const fresh = await step(null,verify)
        assert.ok(fresh.state === 'CONFIRMING' && !fresh.saved && fresh.flow_id === second.flow_id)
        assert.ok(packet.body.equals(pending.body) && packet.proof !== pending.proof)
        if (lastRead) assert.ok(packet.body.equals(lastRead.body) && packet.proof !== lastRead.proof)
        lastRead = packet
        await state('保存前请核对模拟账户 · '+zh+' · '+label)
        console.log('service manual GET, same pending body, fresh proof')
      }
      await step({action:'cancel',source,flow_id:second.flow_id},() => button('取消授权').click())
      await state(empty)
      assert.ok(!existsSync(config))
      assert.deepEqual(forwarded,{GET:4,POST:7})
      assert.deepEqual(intercepted,{GET:2,POST:2})
    } else if (stage === 'SAVE') {
      const reports = await reportPanel(page,origin)
      await reports.load()
      const other = source === 'IBKR' ? 'TIGER' : 'IBKR'
      await reports.click(other)
      await reports.check(other,false)
      await visit()
      await step(null,open)
      await state(empty)
      const choosing = await step({action:'authorize',source},() => button('模拟授权 · '+zh).click())
      await state(zh+' · 选择模拟账户')
      const {option_id} = choosing.choices.find(row => row.label === label)
      const selected = await step({action:'select',source,flow_id:choosing.flow_id,option_id},
        () => button(label).click())
      assert.ok(selected.flow_id && selected.flow_id !== choosing.flow_id)
      await state('保存前请核对模拟账户 · '+zh+' · '+label)
      await language('en')
      await state('Review the demo account before saving · '+en+' · '+label,true)
      const result = await step({action:'confirm',source,flow_id:selected.flow_id,option_id},
        () => button('Confirm simulated link').click())
      assertSaved(result)
      await state('Simulated link saved · '+en+' · '+label,true)
      await reports.check(other,true)
      await reports.click(source)
      await reports.check(source,true)
      await language('zh-CN')
      await state(saved)
      assertSaved(await step(null,verify))
      await state(saved)
      await page.reload()
      await page.setViewportSize({width:320,height:900})
      await visit()
      assertSaved(await step(null,open))
      await state(saved)
      assert.deepEqual(traffic,['GET','authorize','select','confirm','GET','GET'])
      assert.equal(reportReads,1)
    } else {
      await visit()
      const result = await step(null,open)
      if (stage === 'UNLINK') {
        assertSaved(result)
        await state(saved)
        await language('en')
        await state('Simulated link saved · '+en+' · '+label,true)
        const answer = await step({action:'unlink',source,binding_id:result.binding_id},
          () => button('Unlink demo account').click())
        assert.ok(answer.state === 'UNBOUND' && answer.saved === false)
        await state('No simulated account linked',true)
        await language('zh-CN')
        await step(null,verify)
        assert.deepEqual(traffic,['GET','unlink','GET'])
      } else {
        assert.ok(result.state === 'UNBOUND' && result.saved === false)
        assert.deepEqual(traffic,['GET'])
      }
      await state(empty)
    }
  }
  assert.deepEqual(readState(await (await poll()).json()),initial)
  assert.ok(await page.evaluate(() => !sessionStorage.length &&
    Object.keys(localStorage).every(k => k === 'quantlab.language' && ['zh-CN','en'].includes(localStorage[k]))))
  await page.close()
  assert.deepEqual(faults,[])
  assert.equal(nonces.size,traffic.length)
  console.log('PASS',source,stage || '',{traffic,reportReads,controlWrites:0,uniqueRequests:nonces.size,
    forwarded,intercepted})
}
