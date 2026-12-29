import assert from 'node:assert/strict'

export async function exerciseBacktest(page,origin) {
  const panel = page.locator('#backtest')
  const table = panel.locator('table')
  const fields = panel.getByRole('spinbutton')
  const cells = () => table.locator('td').allTextContents()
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
    assert.equal(await table.locator('tbody tr').count(),2)
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
  }
  await run(10,0)
  const expected = ['US-S','USD','17.60','0.18%','2.00','0.21%','1','100.00%',
    'HK-S','HKD','78.00','0.78%','2.00','0.16%','1','100.00%']
  assert.deepEqual(await cells(),expected)
  assert.equal(await table.locator('th').last().textContent(),'胜率')
  await page.locator('button[lang="en"]').click()
  assert.equal(await table.locator('th').last().textContent(),'Win rate')
  assert.deepEqual(await cells(),expected)
  await fields.nth(0).fill('1')
  assert.equal(await table.count(),0)
  await run(1,0)
  const loss = await cells()
  assert.deepEqual([loss[2],loss[6],loss[7]],['−0.04','1','0.00%'])
  assert.deepEqual(loss.slice(8),expected.slice(8))
  await fields.nth(1).fill('102')
  assert.equal(await table.count(),0)
  await fields.nth(3).fill('102')
  await run(1,102)
  const empty = ['0.00','0.00%','0.00','0.00%','0','']
  assert.deepEqual(await cells(),['US-S','USD',...empty,'HK-S','HKD',...empty])
  await page.locator('button[lang="zh-CN"]').click()
  assert.deepEqual(await cells(),['US-S','USD',...empty,'HK-S','HKD',...empty])
  await fields.nth(2).fill('99')
  assert.equal(await table.count(),0)
  assert.ok(await panel.getByRole('button').isDisabled())
}
