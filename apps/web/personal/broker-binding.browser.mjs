// Each real stage runs against the same paused database, with a service restart between stages.
import assert from 'node:assert/strict'
import {isDeepStrictEqual} from 'node:util'
import {readState} from './state.mjs'
import {reportPanel} from './broker-reports.browser.mjs'

export async function exerciseBinding(page,origin,source,stage) {
  const synthetic = source === 'SYNTHETIC'
  const endpoint = origin+'/api/broker-binding'
  const traffic = [], faults = []
  let expected, reply, reportReads = 0
  page.on('pageerror',() => faults.push('script'))
  await page.addInitScript(() => {
    const send = window.fetch
    window.fetch = async (url,options) => {
      if (url !== '/api/broker-binding') return send(url,options)
      if (options.credentials !== 'omit' || options.mode !== 'same-origin' ||
          options.cache !== 'no-store' || options.redirect !== 'error') throw Error('scope')
      const response = await send(url,options)
      if (!window.delayBinding) return response
      window.delayBinding = false
      const body = await response.json()
      return {status:response.status,json:() => new Promise(resolve => {
        window.releaseBinding = () => resolve(body)
      })}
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
      if (!headers.cookie && !headers.authorization && !headers['proxy-authorization'] &&
          (expected === null ? r.method() === 'GET' && r.postData() === null :
            r.method() === 'POST' && isDeepStrictEqual(r.postDataJSON(),expected))) {
        traffic.push(expected?.action ?? 'GET')
        expected = undefined
        return synthetic ? route.fulfill(reply) : route.continue()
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
    console.log('binding',source,stage || '',traffic.at(-1),code)
    return response.json()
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
    await open() // Close this instance after the response arrived but before JSON resolved.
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
    if (stage === 'SAVE') {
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
  console.log('PASS',source,stage || '',{traffic,reportReads,controlWrites:0,intercepted:synthetic})
}
