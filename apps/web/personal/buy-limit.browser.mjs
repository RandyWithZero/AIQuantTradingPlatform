import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'

// Independent expectations for the two fixed tapes, including after a new
// configuration, a later quote, a sale or a restart.
export async function checkFirstFrame(page,data,route,en,outcome,threshold = 0,model = 'offline') {
  const us = route === 'US-S'
  const hold = outcome === 'HOLD'
  const at = '2026-03-09T'+(us ? '13:30' : '05:00')+':00.000Z'
  assert.deepEqual(data.first_frame,{
    route,at,currency:us ? 'USD' : 'HKD',model,action:hold ? 'HOLD' : 'BUY',
    min_move_bps:threshold,price_minor:us ? 1000 : 2000,reference_minor:us ? 990 : 1980,
  })
  const panel = page.locator('#opening-decision')
  await panel.locator('time').waitFor()
  assert.equal(await panel.locator('h3').textContent(),en ? 'First quote decision' : '首帧开仓判断')
  const labels = en ? ['Offline model signal','Opening order outcome','Original threshold (bps)',
    'Original model','First quote','Reference (synthetic prior close)','Market','Quote time (UTC)'] :
    ['离线模型判断','开仓执行结果','当时涨幅阈值（基点）','当时模型','首帧报价','参考价（合成前收）','市场','报价时间（UTC）']
  const values = [
    hold ? (en ? 'Hold · HOLD' : '观望 · HOLD') : (en ? 'Buy signal · BUY' : '买入信号 · BUY'),
    hold ? (en ? 'No opening order' : '未提交开仓订单') :
      outcome === 'FILLED' ? (en ? 'Filled' : '已成交') : (en ? 'Rejected' : '已拒绝'),
    String(threshold),model === 'hold_only' ? (en ? 'Hold only · hold_only' : '只观望 · hold_only') :
      (en ? 'Price threshold · offline' : '涨幅阈值 · offline'),
    us ? '10.00 USD' : '20.00 HKD',us ? '9.90 USD' : '19.80 HKD',
    route,at.replace('T',' ').replace('Z',''),
  ]
  if (outcome === 'REJECTED') {
    labels.push(en ? 'Reason' : '原因')
    values.push(en ? 'Risk limit exceeded · LIMIT_EXCEEDED' : '超过风控限额 · LIMIT_EXCEEDED')
  }
  if (!hold) {
    assert.equal(data.orders[0].status,outcome)
    labels.push(en ? 'Order ID' : '订单号')
    values.push(data.orders[0].order_id)
  }
  assert.deepEqual(await panel.locator('dt').allTextContents(),labels)
  assert.deepEqual(await panel.locator('dd').allTextContents(),values)
  assert.equal(await panel.locator('time').getAttribute('datetime'),at)
}

// Use only the desk's controls and polls. The order reference binds the first
// synthetic instant to SIMULATOR/A, the strategy and the selected market.
export async function exerciseOpening(page,initial,press,poll,first,qty,currency,reason) {
  const {route,at,price_minor} = first
  const hold = reason !== 'BUY_LIMIT'
  const passive = reason === 'HOLD_ONLY'
  const config = {strategy:'demo',model:passive ? 'hold_only' : 'offline',route,qty,max_shares:200,
    max_order_minor:passive ? qty*price_minor : hold ? 500000 : qty*price_minor-1,
    stop_loss_bps:500,min_move_bps:passive ? 101 : hold ? 102 : 0}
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
  function checkDecision(data) {
    checkBook(data)
    assert.deepEqual(data.quotes[0],first)
    assert.deepEqual(data.orders,hold ? [] : [order])
    assert.ok(['RUNNING','COMPLETE'].includes(data.status))
    assert.deepEqual(data.logs.map(l => l.code),['CONFIGURE','START',hold ? 'HOLD' : 'LIMIT_EXCEEDED',
      ...data.quotes.slice(1).map(() => 'HOLD'),...(data.status === 'COMPLETE' ? ['COMPLETE'] : [])])
  }

  await page.locator('fieldset select:has(option[value="HK-S"])').selectOption(route)
  await page.getByRole('spinbutton',{name:/每单股数/}).fill(String(qty))
  if (passive) await page.locator('select[name="model"]').selectOption('hold_only')
  if (hold) await page.locator('input[name="min_move_bps"]').fill(String(config.min_move_bps))
  if (!hold || passive) await page.getByRole('spinbutton',{name:/单笔限额/}).fill(String(config.max_order_minor))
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
  checkDecision(data)

  async function checkPage(lang) {
    const en = lang === 'en'
    assert.equal(await page.locator('html').getAttribute('lang'),lang)
    await checkFirstFrame(page,data,route,en,hold ? 'HOLD' : 'REJECTED',config.min_move_bps,config.model)
    const orders = en ? 'Orders and risk checks' : '订单与风控'
    const empty = en ? ['Booked fills','Strategy results'] : ['已入账成交','策略表现']
    if (hold) empty.push(orders)
    else {
      const row = page.getByRole('table',{name:orders,exact:true}).locator('tbody tr')
      await row.waitFor()
      assert.deepEqual(await row.locator('td').allTextContents(),[
        order_id,'demo',route,currency,en ? 'Buy' : '买入',String(qty),(price_minor/100).toFixed(2),
        en ? 'Rejected' : '已拒绝',en ? 'Risk limit exceeded · LIMIT_EXCEEDED' : '超过风控限额 · LIMIT_EXCEEDED',
        at.replace('T',' ').replace('Z',' UTC')])
      assert.equal(await row.locator('time').getAttribute('datetime'),at)
    }
    for (const name of empty) {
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
    checkDecision(data)
    await checkPage(lang)
  }
  // The remaining HOLD frames must not produce a replacement order.
  while (data.status !== 'COMPLETE') {
    assert.ok(Date.now() < deadline,'Replay did not finish')
    data = await poll()
    checkDecision(data)
  }
  assert.equal(data.quotes.length,5)
  await page.locator('.state strong').filter({hasText:'回放结束'}).waitFor()
  await checkPage('zh-CN')
}
