import assert from 'node:assert/strict'

// Use the desk's own sample request. No route substitution or second API client.
export async function exerciseReports(page,origin) {
  const panel = page.locator('#broker-reports')
  const tables = panel.locator('table')
  const sourceButton = name => panel.getByRole('button',{name,exact:true})
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  await page.getByRole('link',{name:'合成回报'}).click()
  assert.equal(await tables.count(),0)
  const [response] = await Promise.all([
    page.waitForResponse(r => r.url() === origin+'/api/broker-reports'),
    sourceButton('读取样本').click(),
  ])
  assert.equal(response.status(),200)
  assert.equal(response.request().method(),'GET')
  assert.equal(response.request().postData(),null)
  const body = await response.json()
  assert.deepEqual([body.synthetic,body.connected,body.live_enabled,body.allow_options],[true,false,false,false])
  assert.deepEqual(body.sources.map(item => item.source),['IBKR','TIGER'])
  await tables.last().waitFor()

  async function grid(index,title,headers,expected) {
    const table = tables.nth(index)
    assert.ok(await table.isVisible())
    assert.equal(await panel.locator('h3').nth(index).textContent(),title)
    assert.equal(await table.getAttribute('aria-label'),title)
    assert.deepEqual(await table.locator('th').allTextContents(),headers)
    const rows = table.locator('tbody tr')
    assert.equal(await rows.count(),expected.length)
    for (const [i,values] of expected.entries()) {
      const cells = rows.nth(i).locator('td')
      assert.deepEqual(await cells.evaluateAll(nodes => nodes.map(n => n.dataset.label)),headers)
      assert.deepEqual(await cells.allTextContents(),values)
    }
  }
  async function check(source,en) {
    assert.equal(await page.locator('html').getAttribute('lang'),en ? 'en' : 'zh-CN')
    for (const code of ['USD','HKD']) {
      const account = page.locator('.book').filter({hasText:code})
      assert.deepEqual(await account.locator('dd').allTextContents(),['10000.00','0.00','0','0','—'])
    }
    for (const title of en ? ['Strategy results','Orders and risk checks','Booked fills'] :
      ['策略表现','订单与风控','已入账成交']) {
      const section = page.getByRole('region',{name:title,exact:true})
      assert.equal(await section.getByText(en ? 'No records' : '暂无记录',{exact:true}).count(),1)
      assert.equal(await section.locator('table').count(),0)
    }
    assert.equal(await panel.locator('button[aria-pressed=true]').textContent(),source)
    assert.equal(await panel.locator('.quiet').textContent(),en ?
      'Local samples only. No broker connected. Options trading disabled. Excluded from simulator balances and P&L.' :
      '仅本地合成样本。未连接券商，期权交易禁用。不计入模拟账户余额和盈亏。')
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
    assert.equal(await tables.count(),2)
    const us = en ? 'US · US-' : '美国 · US-'
    const hk = en ? 'HK · HK-' : '香港 · HK-'
    await grid(0,source+' · '+(en ? 'Stock fills and positions' : '股票成交与持仓'),en ?
      ['Market','Instrument','Currency','Filled shares','Position (shares)','Fee'] :
      ['市场','产品标识','币种','成交股数','持仓股数','费用'],[
      [us+'S','SYNTH','USD','10','17','1.25'],
      [hk+'S','HK_SYNTH','HKD','200','300','2.30'],
    ])
    await grid(1,source+' · '+(en ? 'Option contracts · Trading disabled' : '期权合约 · 交易禁用'),en ?
      ['Market','Contract','Currency','Contracts','Multiplier','Shares per contract','Total deliverable shares'] :
      ['市场','合约','币种','张数','乘数','每张交割股数','合计交割股数'],[
      [us+'C','SYNTH-C10','USD','1','100','100','100'],
      [us+'P','SYNTH-P12A','USD','3','37','75','225'],
      [hk+'C','HK_SYNTH-C20','HKD','2','50','50','100'],
      [hk+'P','HK_SYNTH-P18A','HKD','3','40','60','180'],
    ])
  }
  await check('IBKR',false)
  await sourceButton('TIGER').click()
  await check('TIGER',false)
  await language('en')
  await check('TIGER',true)
  await page.setViewportSize({width:320,height:900})
  await check('TIGER',true)
  await sourceButton('IBKR').click()
  await check('IBKR',true)
  await language('zh-CN')
  await check('IBKR',false)
}
