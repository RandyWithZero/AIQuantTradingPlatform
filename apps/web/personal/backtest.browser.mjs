import assert from 'node:assert/strict'

export async function exerciseBacktest(page,origin) {
  const panel = page.locator('#backtest')
  const table = panel.locator('table')
  const fields = panel.getByRole('spinbutton')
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
  await page.getByRole('button',{name:'页面导航'}).click()
  await page.getByRole('link',{name:'离线回测'}).click()
  assert.equal(await table.count(),0)
  async function run(qty,threshold) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin+'/api/backtest'),
      panel.getByRole('button').click(),
    ])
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
  await fields.nth(1).fill('102')
  assert.equal(await table.count(),0)
  await fields.nth(3).fill('102')
  await run(1,102)
  const empty = ['0.00','0.00%','0.00','0.00%','0','']
  await checkRows('en',['US-S','USD',...empty],['HK-S','HKD',...empty])
  await page.locator('button[lang="zh-CN"]').click()
  await checkRows('zh-CN',['US-S','USD',...empty],['HK-S','HKD',...empty])
  await fields.nth(2).fill('99')
  assert.equal(await table.count(),0)
  assert.ok(await panel.getByRole('button').isDisabled())
}
