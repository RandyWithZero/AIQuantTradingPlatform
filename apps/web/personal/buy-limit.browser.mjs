import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'

// Use only the desk's controls and polls. The order reference binds the first
// synthetic instant to SIMULATOR/A, the strategy and the selected market.
export async function exerciseBuyLimit(page,initial,press,poll,first,qty,currency) {
  const {route,at,price_minor} = first
  const config = {strategy:'demo',model:'offline',route,qty,max_shares:200,
    max_order_minor:qty*price_minor-1,stop_loss_bps:500,min_move_bps:0}
  const intent = JSON.stringify(['SIMULATOR','A',config.strategy,route,at])
  const order_id = 'I'+createHash('sha256').update(intent).digest('hex')
  const order = {order_id,strategy:config.strategy,route,currency,at,qty,price_minor,
    side:'BUY',exit_id:null,status:'REJECTED',reason:'LIMIT_EXCEEDED'}

  assert.deepEqual(initial.allowed_actions,['configure','start','stop'])
  for (const code of ['USD','HKD']) {
    assert.deepEqual(initial.accounts.find(a => a.currency === code),
      {currency:code,cash_minor:1000000,reserved_minor:0,shares:0,reserved_shares:0})
  }
  function checkBook(data) {
    assert.deepEqual(data.config,config)
    assert.equal(data.valuation_invalid,false)
    for (const key of ['accounts','fills','metrics']) assert.deepEqual(data[key],initial[key])
  }
  function checkRejected(data) {
    checkBook(data)
    assert.deepEqual(data.quotes[0],first)
    assert.deepEqual(data.orders,[order])
    assert.ok(['RUNNING','COMPLETE'].includes(data.status))
    assert.deepEqual(data.logs.map(l => l.code),['CONFIGURE','START','LIMIT_EXCEEDED',
      ...data.quotes.slice(1).map(() => 'HOLD'),...(data.status === 'COMPLETE' ? ['COMPLETE'] : [])])
  }

  await page.locator('fieldset select:has(option[value="HK-S"])').selectOption(route)
  await page.getByRole('spinbutton',{name:/每单股数/}).fill(String(qty))
  await page.getByRole('spinbutton',{name:/单笔限额/}).fill(String(config.max_order_minor))
  const configured = await press('应用配置')
  checkBook(configured)
  assert.equal(configured.status,'PAUSED')
  assert.deepEqual(configured.orders,[])
  const started = await press('自动运行')
  checkBook(started)
  assert.equal(started.status,'RUNNING')
  assert.deepEqual(started.orders,[])
  let data = started
  const deadline = Date.now()+18000
  do {
    assert.ok(Date.now() < deadline,'Opening decision not observed')
    data = await poll()
    checkBook(data)
    if (!data.quotes.length) assert.deepEqual(data.orders,[])
  } while (!data.quotes.length)
  checkRejected(data)

  async function checkPage(lang) {
    const en = lang === 'en'
    assert.equal(await page.locator('html').getAttribute('lang'),lang)
    const orders = page.getByRole('table',{name:en ? 'Orders and risk checks' : '订单与风控',exact:true})
    const row = orders.locator('tbody tr')
    await row.waitFor()
    assert.deepEqual(await row.locator('td').allTextContents(),[
      order_id,'demo',route,currency,en ? 'Buy' : '买入',String(qty),(price_minor/100).toFixed(2),
      en ? 'Rejected' : '已拒绝',en ? 'Risk limit exceeded · LIMIT_EXCEEDED' : '超过风控限额 · LIMIT_EXCEEDED',
      at.replace('T',' ').replace('Z',' UTC')])
    assert.equal(await row.locator('time').getAttribute('datetime'),at)
    for (const name of en ? ['Booked fills','Strategy results'] : ['已入账成交','策略表现']) {
      const panel = page.getByRole('region',{name,exact:true})
      assert.equal(await panel.locator('table').count(),0)
      assert.ok(await panel.getByText(en ? 'No records' : '暂无记录',{exact:true}).isVisible())
    }
    for (const label of ['US-S · USD','HK-S · HKD']) {
      const book = page.locator('.book').filter({hasText:label})
      assert.deepEqual((await book.locator('dt').allTextContents()).slice(0,4),en ?
        ['Total cash','Of which reserved','Remaining shares','Of which reserved for sale'] :
        ['总现金','其中预留','剩余持仓（股）','其中卖出冻结（股）'])
      assert.deepEqual((await book.locator('dd').allTextContents()).slice(0,4),['10000.00','0.00','0','0'])
    }
  }

  await checkPage('zh-CN')
  for (const lang of ['en','zh-CN']) {
    await page.locator('button[lang="'+lang+'"]').click()
    await checkPage(lang)
    data = await poll()
    checkRejected(data)
    await checkPage(lang)
  }
  // The remaining HOLD frames must not produce a replacement order.
  while (data.status !== 'COMPLETE') {
    assert.ok(Date.now() < deadline,'Replay did not finish')
    data = await poll()
    checkRejected(data)
  }
  assert.equal(data.quotes.length,5)
  await page.locator('.state strong').filter({hasText:'回放结束'}).waitFor()
  await checkPage('zh-CN')
}
