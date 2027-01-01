import assert from 'node:assert/strict'
import {checkFirstFrame} from './buy-limit.browser.mjs'

// Independent EXIT fixture amounts in cents, in booking order. The rejected sale has no row.
async function checkFillCash(page,data,en,count) {
  const us = data.config.route === 'US-S'
  const expected = us ? [-10100n,3972n,5828n] : [-400100n,202900n,196900n]
  const balances = {USD:1000000n,HKD:1000000n}
  const table = page.getByRole('table',{name:en ? 'Booked fills' : '已入账成交',exact:true})
  const header = en ? 'Cash change (after fees)' : '现金变动（含费）'
  assert.equal(await table.locator('th').nth(9).textContent(),header)
  const rows = table.locator('tbody tr')
  assert.equal(data.fills.length,count)
  assert.equal(await rows.count(),count)
  for (const [i,f] of data.fills.entries()) {
    const cells = rows.nth(i).locator('td')
    const cash = cells.nth(9)
    assert.equal(await cash.getAttribute('data-label'),header)
    const [direction,amount,code] = (await cash.textContent()).split(' ')
    assert.equal(code,us ? 'USD' : 'HKD')
    assert.equal(code,f.currency)
    assert.equal(direction,expected[i] < 0n ? (en ? 'Outflow' : '流出') : (en ? 'Inflow' : '流入'))
    assert.match(amount,/^[+−]\d+\.\d{2}$/)
    const cents = BigInt(amount.replace('−','-').replace('.',''))
    assert.equal(cents,expected[i])
    const gross = BigInt(f.qty)*BigInt(f.price_minor)
    assert.equal(cents,(f.side === 'SELL' ? gross : -gross)-BigInt(f.fee_minor))
    balances[code] += cents
    const side = f.side === 'SELL' ? (en ? 'Sell' : '卖出') : (en ? 'Buy' : '买入')
    assert.deepEqual(await cells.allTextContents(),[
      f.execution_id,f.order_id,f.strategy,f.route,code,side,String(f.qty),
      (f.price_minor/100).toFixed(2),(f.fee_minor/100).toFixed(2),[direction,amount,code].join(' '),
      f.at.replace('T',' ').replace('Z',' UTC')])
    if (page.viewportSize().width === 320) {
      assert.ok(await cash.evaluate(cell => {
        cell.scrollIntoView({block:'center'})
        const value = cell.querySelector('span')
        const r = value.getBoundingClientRect()
        const label = getComputedStyle(cell,'::before')
        return innerWidth === 320 && label.content !== 'none' && label.visibility === 'visible' &&
          value.checkVisibility({opacityProperty:true,visibilityProperty:true}) &&
          document.elementFromPoint(r.left+r.width/2,r.top+r.height/2) === value &&
          r.width > 0 && r.height > 0 && r.left >= 0 && r.right <= innerWidth &&
          r.top >= 0 && r.bottom <= innerHeight && cell.scrollWidth <= cell.clientWidth &&
          document.documentElement.scrollWidth <= innerWidth
      }))
    }
  }
  for (const a of data.accounts) {
    assert.equal(balances[a.currency],BigInt(a.cash_minor))
    const book = page.locator('.book').filter({hasText:' · '+a.currency})
    assert.equal(await book.locator('dd').first().textContent(),(a.cash_minor/100).toFixed(2))
  }
}

async function checkExitDecision(page,data,route,en) {
  assert.equal(data.config.min_move_bps,102)
  await checkFirstFrame(page,data,route,en,'FILLED',0)
  const settings = page.getByRole('region',{name:en ? 'Strategy settings' : '策略配置',exact:true})
  // Check both thresholds and the original decision in one view, without editing the draft.
  assert.deepEqual(await settings.evaluate(section => {
    const opening = section.querySelector('#opening-decision')
    opening.scrollIntoView({block:'start'})
    const current = section.querySelector('input[name="min_move_bps"]')
    const fields = [...opening.querySelectorAll('dd')].slice(0,3)
    const visible = [current,...fields].every(node => {
      const r = node.getBoundingClientRect()
      return r.width > 0 && r.height > 0 && r.top >= 0 && r.bottom <= innerHeight &&
        r.left >= 0 && r.right <= innerWidth && getComputedStyle(node).visibility === 'visible'
    })
    return [visible,current.labels[0].textContent,current.value,...fields.map(n => n.textContent)]
  }),[true,en ? 'Signal threshold (bps)' : '信号阈值（基点）','102',
    en ? 'Buy signal · BUY' : '买入信号 · BUY',en ? 'Filled' : '已成交','0'])
}

export async function checkReopenedExit(page,data,lang) {
  const en = lang === 'en'
  const route = data.config.route
  const us = route === 'US-S'
  assert.equal(await page.locator('html').getAttribute('lang'),lang)
  assert.equal(await page.locator('.state strong').textContent(),'SIMULATOR / A · '+(en ? 'Paused' : '已暂停'))
  await checkExitDecision(page,data,route,en)
  const table = name => page.getByRole('table',{name,exact:true}).locator('tbody tr')
  const stamp = at => at.replace('T',' ').replace('Z',' UTC')
  const amount = minor => (minor/100).toFixed(2)
  const side = row => row.side === 'SELL' ? (en ? 'Sell' : '卖出') : (en ? 'Buy' : '买入')
  const orders = table(en ? 'Orders and risk checks' : '订单与风控')
  assert.equal(await orders.count(),4)
  for (const [i,o] of data.orders.entries()) {
    const result = i === 1 ? [en ? 'Rejected' : '已拒绝',
      en ? 'Risk limit exceeded · LIMIT_EXCEEDED' : '超过风控限额 · LIMIT_EXCEEDED'] :
      [en ? 'Filled' : '已成交','—']
    assert.deepEqual(await orders.nth(i).locator('td').allTextContents(),[
      o.order_id,o.strategy,o.route,o.currency,side(o),String(o.qty),amount(o.price_minor),...result,stamp(o.at)])
  }
  await checkFillCash(page,data,en,3)
  const loss = en ? 'Loss' : '亏损'
  assert.deepEqual(await table(en ? 'Strategy results' : '策略表现').locator('td').allTextContents(),
    ['demo',us ? 'USD' : 'HKD','−3.00 '+loss,'−0.03% '+loss,'3.00','0.00%',us ? '0.03%' : '0.71%','−3.00','1'])
  for (const a of data.accounts) {
    const id = a.currency === 'USD' ? 'US-S' : 'HK-S'
    const book = page.locator('.book').filter({hasText:id+' · '+a.currency})
    assert.deepEqual(await book.locator('dd').allTextContents(),[amount(a.cash_minor),'0.00','0','0',
      id === route ? amount(data.quotes.at(-1).price_minor) : '—'])
  }
  const events = table(en ? 'Event log' : '事件日志')
  assert.deepEqual(await events.locator('td:first-child').allTextContents(),data.logs.map(l => l.code))
  assert.deepEqual(await events.last().locator('td').allTextContents(),[
    'RECONCILED',en ? 'Restart reconciliation complete' : '重启对账完成',stamp(data.logs.at(-1).at)])
}

// The first pause must precede the second frame. Never retry a missed window.
export async function exerciseExit(page,paused,press,writes) {
  assert.equal(paused.status,'PAUSED')
  assert.equal(paused.quotes.length,1)
  assert.ok(paused.allowed_actions.includes('exit'))
  const route = paused.config.route
  const us = route === 'US-S'
  const currency = us ? 'USD' : 'HKD'
  const first = us ? 4 : 100
  const rest = us ? 6 : 100
  const form = page.getByRole('region',{name:/^(模拟减仓|Reduce position)$/})
  const quantity = form.getByRole('spinbutton')
  const button = form.getByRole('button')
  const book = page.locator('.book').filter({hasText:route})
  const cells = (name,selector) => page.getByRole('table',{name,exact:true}).locator(selector)
  const excessive = us ? '11' : '300'
  await quantity.fill(excessive)
  await form.getByText('卖出股数超过持仓',{exact:true}).waitFor()
  assert.ok(await button.isDisabled())

  // The next quote exceeds this cap for a full sale but allows both smaller orders.
  const cap = us ? 10000 : 400000
  const market = page.locator('select[aria-describedby="market-lock"]')
  const stopLoss = page.locator('input[aria-describedby~="stop-limit"]')
  const orderCap = page.getByRole('spinbutton',{name:/单笔限额|Order cap/})
  const apply = page.getByRole('button',{name:/^(应用配置|Apply settings)$/})
  const settings = page.getByRole('region',{name:/^(策略配置|Strategy settings)$/})
  const stopValue = settings.locator('#config-stop_loss_bps-converted')
  const capValue = settings.locator('#config-max_order_minor-converted')
  const discard = settings.getByRole('button',{name:/^(放弃修改，恢复已确认配置|Discard changes and restore confirmed settings)$/})
  const start = page.locator('.actions .primary')
  const stop = page.locator('button.stop')
  async function checkFields(config) {
    // Include the locked market, which native form submission would omit.
    const values = await settings.locator('input,select').evaluateAll(nodes =>
      Object.fromEntries(nodes.map(node => [node.name,node.value])))
    assert.deepEqual(values,Object.fromEntries(Object.entries(config).map(([key,value]) => [key,String(value)])))
  }
  const beforeEdit = writes.slice()
  await checkFillCash(page,paused,false,1)
  assert.equal(paused.config.stop_loss_bps,500)
  // Change just one setting at a time. Only HK order size needs whole lots.
  const size = page.getByRole('spinbutton',{name:/每单股数/})
  const positionLimit = page.getByRole('spinbutton',{name:/持仓上限/})
  for (const [input,field] of [[size,'qty'],[positionLimit,'max_shares'],[orderCap,'max_order_minor']]) {
    const wholeLots = !us && field === 'qty'
    const highest = wholeLots ? '999999900' : '999999999'
    assert.equal(await input.getAttribute('max'),'999999999')
    assert.equal(await input.getAttribute('step'),wholeLots ? '100' : '1')
    for (const invalid of wholeLots ? ['1000000000','999999999'] : ['1000000000']) {
      await input.fill(invalid)
      assert.ok(await apply.isDisabled())
      if (input === orderCap) assert.equal(await capValue.count(),0)
      await input.press('Enter')
      assert.equal(await input.inputValue(),invalid)
      assert.ok(await apply.isDisabled())
      assert.deepEqual(writes,beforeEdit)
      await input.fill(highest)
      assert.equal(await input.inputValue(),highest)
      if (input === orderCap) assert.equal(await capValue.textContent(),'草稿 · 9999999.99 '+currency)
      assert.ok(await apply.isEnabled())
    }
    await input.fill(String(paused.config[field]))
    assert.equal(await input.inputValue(),String(paused.config[field]))
    assert.ok(await apply.isDisabled())
    assert.deepEqual(writes,beforeEdit)
  }
  await orderCap.fill(String(cap))
  await stopLoss.fill('501')
  await stopLoss.press('Enter')
  for (const lang of ['zh-CN','en','zh-CN']) {
    if (await page.locator('html').getAttribute('lang') !== lang)
      await page.locator('button[lang="'+lang+'"]').click()
    const en = lang === 'en'
    assert.ok(await market.isDisabled())
    assert.equal(await market.inputValue(),route)
    assert.equal(await page.locator('#market-lock').innerText(),
      (en ? 'The first quote locked the market to ' : '首条行情已锁定市场为 ')+route)
    assert.equal(await page.locator('#stop-limit').innerText(),en ?
      'Stop loss exceeds the confirmed limit. After a fill, keep or lower the stop loss. Maximum (bps) 500' :
      '止损超过已确认上限。 已有成交，止损只能持平或收紧。上限（基点） 500')
    assert.equal(await stopLoss.inputValue(),'501')
    assert.equal(await stopValue.count(),0)
    assert.equal(await stopLoss.getAttribute('aria-describedby'),'stop-limit')
    assert.equal(await capValue.textContent(),(en ? 'Draft' : '草稿')+' · '+(us ? '100.00 USD' : '4000.00 HKD'))
    assert.equal(await stopLoss.getAttribute('aria-invalid'),'true')
    assert.equal(await orderCap.inputValue(),String(cap))
    assert.equal(await stopLoss.getAttribute('max'),'500')
    assert.ok(await apply.isDisabled())
    assert.ok(await stop.isEnabled())
    assert.deepEqual(writes,beforeEdit)
  }
  // Restoring the strategy cannot make an oversized sale eligible.
  assert.equal(await discard.getAttribute('type'),'button')
  await discard.click()
  await checkFields(paused.config)
  assert.equal(await stopValue.textContent(),'已保存 · 5.00%')
  assert.equal(await capValue.textContent(),'已保存 · 5000.00 '+currency)
  assert.equal(await quantity.inputValue(),excessive)
  assert.ok(await quantity.isEnabled())
  assert.ok(await button.isDisabled())
  assert.deepEqual(writes,beforeEdit)
  await orderCap.fill(String(cap))
  // A tighter draft does not become the ceiling until acknowledged.
  for (const value of ['400','500']) {
    await stopLoss.fill(value)
    assert.equal(await stopValue.textContent(),value === '400' ? '草稿 · 4.00%' : '草稿 · 5.00%')
    assert.equal(await stopLoss.getAttribute('max'),'500')
    assert.equal(await stopLoss.getAttribute('aria-invalid'),null)
    assert.ok(await apply.isEnabled())
  }
  const accepted = us ? 500 : 400
  if (!us) await stopLoss.fill(String(accepted))
  // The accepted threshold can now differ from the one that produced the BUY.
  await settings.locator('input[name="min_move_bps"]').fill('102')
  const limited = await press('应用配置')
  assert.deepEqual(limited.config,{...paused.config,max_order_minor:cap,stop_loss_bps:accepted,min_move_bps:102})
  assert.deepEqual(limited.first_frame,paused.first_frame)
  await quantity.fill(String(first+rest))
  assert.equal(await stopLoss.getAttribute('max'),String(accepted))
  assert.ok(await stop.isEnabled())
  assert.ok(await button.isEnabled())
  const denied = await press('提交模拟卖出')
  const refusal = denied.orders.at(-1)
  assert.deepEqual([refusal.exit_id,refusal.side,refusal.status,refusal.reason],
    [limited.exit_id,'SELL','REJECTED','LIMIT_EXCEEDED'])
  for (const key of ['accounts','metrics','quotes','fills']) assert.deepEqual(denied[key],paused[key])
  await cells('订单与风控','tbody tr').nth(1).waitFor()
  for (const lang of ['zh-CN','en','zh-CN']) {
    if (await page.locator('html').getAttribute('lang') !== lang)
      await page.locator('button[lang="'+lang+'"]').click()
    const en = lang === 'en'
    await checkFirstFrame(page,denied,route,en,'FILLED')
    const result = cells(en ? 'Orders and risk checks' : '订单与风控','tbody tr:last-child td')
    assert.deepEqual((await result.allTextContents()).slice(7,9),en ?
      ['Rejected','Risk limit exceeded · LIMIT_EXCEEDED'] : ['已拒绝','超过风控限额 · LIMIT_EXCEEDED'])
    await checkFillCash(page,denied,en,1)
  }

  // Use the latest acknowledged limits, not the initial pause defaults.
  assert.deepEqual(denied.config,limited.config)
  const beforeDiscard = writes.slice()
  const invalid = us ? '4.0000000000000001' : '100.000000000000001'
  await quantity.fill(invalid)
  assert.ok(await button.isDisabled())
  await quantity.press('Enter')
  for (const lang of ['en','zh-CN']) {
    await page.locator('button[lang="'+lang+'"]').click()
    assert.equal(await quantity.inputValue(),invalid)
    assert.ok(await quantity.isEditable())
    assert.equal(await form.getByRole('status').textContent(),lang === 'en' ?
      'Use whole shares, in lots of 100 for Hong Kong.' : '请输入正整数股，港股须为 100 股的整数倍。')
    assert.ok(await button.isDisabled())
    assert.ok(await stop.isEnabled())
    assert.deepEqual(writes,beforeDiscard)
  }
  await quantity.fill(String(first))
  assert.equal(await form.getByRole('status').count(),0)
  assert.ok(await button.isEnabled())
  assert.ok(await discard.isDisabled())
  const edits = {qty:0,max_shares:123,max_order_minor:1,stop_loss_bps:accepted+1}
  if (Object.hasOwn(denied.config,'min_move_bps')) edits.min_move_bps = 17
  for (const [key,value] of Object.entries(edits))
    await settings.locator('input[name="'+key+'"]').fill(String(value))
  await page.locator('button[lang="en"]').click()
  await checkFields({...denied.config,...edits})
  assert.equal(await discard.textContent(),'Discard changes and restore confirmed settings')
  assert.equal(await quantity.inputValue(),String(first))
  assert.ok(await quantity.isDisabled())
  assert.ok(await button.isDisabled())
  assert.ok(await apply.isDisabled())
  assert.ok(await start.isDisabled())
  assert.ok(await stop.isEnabled())
  await discard.click()
  for (const lang of ['en','zh-CN']) {
    if (lang === 'zh-CN') await page.locator('button[lang="zh-CN"]').click()
    assert.equal(await page.locator('html').getAttribute('lang'),lang)
    await checkFields(denied.config)
    assert.ok(await market.isDisabled())
    assert.equal(await stopLoss.getAttribute('max'),String(accepted))
    assert.equal(await stopLoss.getAttribute('aria-invalid'),null)
    assert.equal(await page.locator('.state .quiet').count(),0)
    assert.ok(await apply.isDisabled())
    assert.ok(await discard.isDisabled())
    assert.ok(await stop.isEnabled())
    assert.ok(await start.isEnabled())
    assert.equal(await quantity.inputValue(),String(first))
    assert.ok(await quantity.isEnabled())
    assert.ok(await button.isEnabled())
    assert.deepEqual(writes,beforeDiscard)
  }

  let before = denied
  for (const [i,qty] of [first,rest].entries()) {
    if (i) await quantity.fill(String(qty))
    const after = await press('提交模拟卖出')
    assert.equal(after.status,'PAUSED')
    assert.equal(after.orders.length,i+3)
    assert.equal(after.fills.length,i+2)
    assert.deepEqual(after.fills.slice(0,-1),before.fills)
    const order = after.orders.at(-1)
    const fill = after.fills.at(-1)
    assert.deepEqual([order.exit_id,order.side,order.status,fill.order_id,fill.qty,fill.fee_minor],
      [before.exit_id,'SELL','FILLED',order.order_id,qty,100])
    await cells('已入账成交','tbody tr').nth(i+1).waitFor()
    const stats = i === 0 ?
      ['demo',currency,us ? '−0.08' : '68.00',us ? '0.00%' : '0.68%','2.00','—','0.01%',us ? '−0.68' : '28.50','0'] :
      ['demo',currency,'−3.00','−0.03%','3.00','0.00%',us ? '0.03%' : '0.71%','−3.00','1']
    for (const lang of ['zh-CN','en','zh-CN']) {
      if (await page.locator('html').getAttribute('lang') !== lang)
        await page.locator('button[lang="'+lang+'"]').click()
      const en = lang === 'en'
      await checkExitDecision(page,after,route,en)
      await checkFillCash(page,after,en,i+2)
      const [strategy,unit,net,rate,...metricTail] = stats
      const outcome = i === 0 && !us ? (en ? 'Gain' : '盈利') : (en ? 'Loss' : '亏损')
      const rateOutcome = i === 0 && us ? (en ? 'Flat' : '持平') : outcome
      assert.deepEqual(await cells(en ? 'Strategy results' : '策略表现','td').allTextContents(),
        [strategy,unit,net+' '+outcome,rate+' '+rateOutcome,...metricTail])
      assert.deepEqual(await book.locator('dd').allTextContents(),[
        i ? '9997.00' : us ? '9938.72' : '8028.00','0.00',i ? '0' : String(rest),'0',
        i ? (us ? '9.90' : '19.80') : (us ? '10.20' : '20.40')])
      const prices = us ? ['10.18','9.88'] : ['20.30','19.70']
      const sale = cells(en ? 'Booked fills' : '已入账成交','tbody tr:last-child td')
      assert.deepEqual((await sale.allTextContents()).slice(0,9),
        [fill.execution_id,order.order_id,'demo',route,currency,en ? 'Sell' : '卖出',String(qty),prices[i],'1.00'])
      const result = cells(en ? 'Orders and risk checks' : '订单与风控','tbody tr:last-child td')
      assert.deepEqual((await result.allTextContents()).slice(7,9),[en ? 'Filled' : '已成交','—'])
      if (i) await page.getByText(en ? 'No shares held' : '当前无持仓',{exact:true}).waitFor()
    }
    before = after
  }
  assert.ok(await button.isDisabled())
  assert.ok(await market.isDisabled())
  assert.ok(await stop.isEnabled())
  assert.equal(await stopLoss.getAttribute('max'),String(accepted))
  await stopLoss.fill(String(accepted+1))
  assert.ok(await apply.isDisabled())
  await stopLoss.fill(String(accepted))
  assert.ok(await start.isEnabled())
  const viewport = page.viewportSize()
  await page.setViewportSize({width:320,height:viewport.height})
  const beforeLookup = writes.slice()
  async function orderRow(id,en) {
    const table = page.getByRole('table',{name:en ? 'Orders and risk checks' : '订单与风控',exact:true})
    const rows = table.locator('tbody tr')
    // Read the rendered ID text itself, independently of the adjacent button's name and value.
    const ids = await rows.evaluateAll(nodes => nodes.map(row => {
      const cell = row.cells[0].querySelector('span')
      const text = cell.firstChild
      if (text?.nodeType !== Node.TEXT_NODE || !cell.checkVisibility({opacityProperty:true,visibilityProperty:true}))
        return null
      const range = document.createRange()
      range.selectNodeContents(text)
      const box = range.getBoundingClientRect()
      return box.width && box.height ? text.data : null
    }))
    assert.equal(ids.length,4)
    assert.equal(ids.filter(value => value === id).length,1,'Expected one visible order ID in the first column')
    return rows.nth(ids.indexOf(id))
  }
  // The two sales can have the same size. Match by order ID even across language changes.
  for (const i of [2,3,1]) {
    const id = before.orders[i].order_id
    const fill = before.fills.find(f => f.order_id === id)
    assert.equal(!!fill,i !== 1)
    const row = await orderRow(id,false)
    const lookup = row.getByRole('button',{name:'查看成交 · 订单号 '+id,exact:true})
    assert.equal(await lookup.count(),1,'View fills must belong to the displayed order')
    await lookup.click()
    assert.equal(await page.evaluate(() => document.activeElement.id),'fills-title')
    for (const lang of ['en','zh-CN']) {
      const en = lang === 'en'
      await page.locator('button[lang="'+lang+'"]').click()
      const selected = await orderRow(id,en)
      const panel = page.getByRole('region',{name:en ? 'Booked fills' : '已入账成交',exact:true})
      assert.ok(await selected.getByRole('button',{name:(en ? 'View fills · Order ID ' : '查看成交 · 订单号 ')+id,
        exact:true,pressed:true}).isVisible())
      assert.equal(await panel.getByRole('status').innerText(),(en ? 'Showing fills for order ' : '仅显示此订单的成交 · ')+id)
      if (fill) {
        assert.equal(await panel.locator('tbody tr').count(),1)
        assert.deepEqual((await panel.locator('td').allTextContents()).slice(0,2),[fill.execution_id,id])
      } else {
        assert.equal(await panel.locator('table').count(),0)
        assert.ok(await panel.getByText(en ? 'No fills booked for this order yet.' :
          '此订单暂无已入账成交。',{exact:true}).isVisible())
      }
      assert.ok(await panel.getByRole('button',{name:en ? 'Clear selection and show all fills' :
        '清除选择，显示全部成交',exact:true}).isVisible())
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth))
      assert.equal(await book.locator('dd').first().textContent(),'9997.00')
      assert.ok(await stop.isEnabled())
    }
  }
  await page.getByRole('button',{name:'清除选择，显示全部成交'}).click()
  assert.equal(await page.locator('.show-fills[aria-pressed=true]').count(),0)
  assert.deepEqual(writes,beforeLookup)
  for (const lang of ['en','zh-CN']) {
    await page.locator('button[lang="'+lang+'"]').click()
    await checkFillCash(page,before,lang === 'en',3)
  }
  await page.setViewportSize(viewport)
  return before
}
