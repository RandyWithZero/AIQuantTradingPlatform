import assert from 'node:assert/strict'

export async function exerciseBacktest(page,origin,initial) {
  const panel = page.locator('#backtest')
  const table = panel.locator('table')
  const fields = panel.getByRole('spinbutton')
  const submit = panel.locator('button[type=submit]')
  const copy = panel.locator('button[type=button]')
  const source = panel.locator('#confirmed-inputs')
  const draft = page.locator('#order-size')
  const signal = page.locator('input[name=min_move_bps]')
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  const inputs = () => fields.evaluateAll(nodes => nodes.map(node => node.value))
  let sample = null
  let submitting = false
  const unexpected = []
  await page.route('**/*',async route => {
    const request = route.request()
    if (request.method() === 'GET' && request.url() === origin+'/api/state')
      return sample ? route.fulfill({json:sample}) : route.continue()
    if (submitting && request.method() === 'POST' && request.url() === origin+'/api/backtest') {
      submitting = false
      const locked = await panel.locator('fieldset:disabled').first().waitFor({timeout:2500})
        .then(() => copy.isDisabled(),() => false)
      if (!locked) unexpected.push('copy unlocked during backtest')
      return route.continue()
    }
    unexpected.push(request.method())
    return route.abort()
  })
  const checkLocal = async () => {
    assert.deepEqual(unexpected,[])
    assert.equal(await page.evaluate(() => window.navReads.extra),0)
  }
  async function copyOnly(en,expected) {
    assert.equal(await copy.textContent(),en ? 'Use confirmed parameters' : '带入已确认参数')
    assert.equal(submitting,false)
    await checkLocal()
    await copy.click()
    assert.deepEqual(await inputs(),expected)
    assert.equal(await table.count(),0)
    assert.equal(await panel.locator('[role=alert]').count(),0)
    await checkLocal()
  }
  async function checkRows(locale,us,hk) {
    const headers = locale === 'en' ?
      ['Market','Currency','Net P&L','Return','Fees','Max drawdown','Closed trades','Win rate'] :
      ['市场','币种','净收益','收益率','费用','最大回撤','已平仓笔数','胜率']
    assert.equal(await page.locator('html').getAttribute('lang'),locale)
    assert.deepEqual(await table.locator('th').allTextContents(),headers)
    const rows = table.locator('tbody tr')
    assert.equal(await rows.count(),2)
    for (const [index,expected] of [us,hk].entries()) {
      const cells = rows.nth(index).locator('td')
      assert.deepEqual(await cells.evaluateAll(nodes => nodes.map(node => node.dataset.label)),headers)
      assert.deepEqual(await cells.allTextContents(),expected)
    }
  }
  await page.evaluate(() => { window.navReads.armed = true })
  await page.getByRole('button',{name:'页面导航'}).click()
  await page.getByRole('link',{name:'离线回测'}).click()
  assert.deepEqual([initial.config.route,initial.config.qty,initial.config.min_move_bps],['US-S',10,0])
  assert.equal(await table.count(),0)
  async function run(qty,threshold) {
    // Only a deliberate submit may reach the service. Hold that one request
    // until the pending state is visible, even for a very fast local reply.
    submitting = true
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin+'/api/backtest'),
      submit.click(),
    ])
    assert.equal(submitting,false)
    await checkLocal()
    assert.equal(response.status(),200)
    const config = {'US-S':{qty,min_move_bps:threshold},'HK-S':{qty:100,min_move_bps:threshold}}
    assert.deepEqual(response.request().postDataJSON(),config)
    const body = await response.json()
    assert.equal(body.mode,'BACKTEST')
    assert.deepEqual(body.config,config)
    await table.waitFor()
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
  }
  await run(10,0)
  const ten = ['US-S','USD','17.60','0.18%','2.00','0.21%','1','100.00%']
  const hk = ['HK-S','HKD','78.00','0.78%','2.00','0.16%','1','100.00%']
  await checkRows('zh-CN',ten,hk)
  await page.locator('button[lang="en"]').click()
  await checkRows('en',ten,hk)
  await fields.nth(0).fill('1')
  assert.equal(await table.count(),0)
  await run(1,0)
  const one = ['US-S','USD','−0.04','0.00%','2.00','0.03%','1','0.00%']
  await checkRows('en',one,hk)
  await page.locator('button[lang="zh-CN"]').click()
  await checkRows('zh-CN',one,hk)
  await page.locator('button[lang="en"]').click()
  await checkRows('en',one,hk)
  // A different, unsaved market, lot and threshold must never become the source.
  await page.locator('select[name=route]').selectOption('HK-S')
  await draft.fill('300')
  await signal.fill('77')
  await language('zh-CN')
  await checkRows('zh-CN',one,hk)
  assert.equal(await source.textContent(),'US-S · 股数 10 · 涨幅阈值（基点） 0')
  await copyOnly(false,['10','0','100','0'])
  assert.equal(await source.locator('strong').count(),0)
  await language('en')
  assert.deepEqual(await inputs(),['10','0','100','0'])
  assert.equal(await draft.inputValue(),'300')
  assert.equal(await signal.inputValue(),'77')
  assert.equal(await page.locator('select[name=route]').inputValue(),'HK-S')
  await fields.nth(0).fill('1')
  await fields.nth(1).fill('102')
  assert.equal(await table.count(),0)
  await fields.nth(3).fill('102')
  await run(1,102)
  const empty = ['0.00','0.00%','0.00','0.00%','0','']
  await checkRows('en',['US-S','USD',...empty],['HK-S','HKD',...empty])
  await page.locator('button[lang="zh-CN"]').click()
  await checkRows('zh-CN',['US-S','USD',...empty],['HK-S','HKD',...empty])
  // Only regular polls are intercepted below. No configure request or extra GET.
  sample = {...initial,config:{...initial.config,route:'HK-S',qty:200,min_move_bps:83}}
  await source.filter({hasText:'HK-S'}).waitFor()
  assert.deepEqual(await inputs(),['1','102','100','102'])
  await draft.fill('400')
  await signal.fill('91')
  await language('en')
  await checkRows('en',['US-S','USD',...empty],['HK-S','HKD',...empty])
  assert.equal(await source.textContent(),'HK-S · Shares 200 · Threshold (bps) 83')
  await copyOnly(true,['1','102','200','83'])
  await language('zh-CN')
  assert.deepEqual(await inputs(),['1','102','200','83'])
  assert.equal(await draft.inputValue(),'400')
  assert.equal(await signal.inputValue(),'91')
  sample = structuredClone(sample)
  delete sample.config.min_move_bps
  const legacy = source.locator('strong')
  await legacy.waitFor()
  assert.match(await legacy.textContent(),/旧配置缺少涨幅阈值，使用默认值 0 基点。/)
  assert.deepEqual(await inputs(),['1','102','200','83'])
  await language('en')
  assert.ok((await legacy.textContent()).includes('Threshold missing in older settings. Using the default of 0 bps.'))
  await copyOnly(true,['1','102','200','0'])
  sample = {...initial,status:'REVIEW',allowed_actions:[]}
  await page.locator('.state strong').filter({hasText:'Reconciliation required'}).waitFor()
  assert.equal(await source.textContent(),'Waiting for verified settings')
  assert.ok(await copy.isDisabled())
  await language('zh-CN')
  assert.equal(await source.textContent(),'等待核实配置')
  assert.ok(await copy.isDisabled())
  assert.deepEqual(await inputs(),['1','102','200','0'])
  sample = null
  await source.filter({hasText:'US-S'}).waitFor()
  assert.deepEqual(await inputs(),['1','102','200','0'])
  await fields.nth(2).fill('99')
  assert.equal(await table.count(),0)
  assert.ok(await submit.isDisabled())
  await copyOnly(false,['10','0','99','0'])
  assert.ok(await submit.isDisabled())
  await checkLocal()
}
