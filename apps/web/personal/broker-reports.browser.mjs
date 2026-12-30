import assert from 'node:assert/strict'
import {writeFileSync} from 'node:fs'
import {join} from 'node:path'

export async function reportPanel(page,origin) {
  const panel = page.locator('#broker-reports')
  const tables = panel.locator('table')
  const click = name => panel.getByRole('button',{name,exact:true}).click()
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  await page.getByRole('link',{name:'合成回报'}).click()
  assert.equal(await tables.count(),0)

  async function load(status = 200) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin+'/api/broker-reports'),
      click('读取样本'),
    ])
    assert.equal(response.status(),status)
    assert.equal(response.request().method(),'GET')
    assert.equal(response.request().postData(),null)
    return response.json()
  }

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
  async function checkScope(source,en) {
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
  }
  async function check(source,en,alternate = false) {
    await tables.last().waitFor()
    await checkScope(source,en)
    assert.equal(await panel.getByRole('alert').count(),0)
    assert.equal(await tables.count(),2)
    const us = en ? 'US · US-' : '美国 · US-'
    const hk = en ? 'HK · HK-' : '香港 · HK-'
    const matched = en ? 'Matched' : '已匹配'
    await grid(0,source+' · '+(en ? 'Stock purchases and positions' : '股票买入成交与持仓'),en ?
      ['Market','Instrument','Currency','Order check','Original limit per share','Fill price per share',
        'Filled shares','Position (shares)','Fee'] :
      ['市场','产品标识','币种','原委托核对','原限价（每股）','成交价（每股）','成交股数','持仓股数','费用'],alternate ? [
      [us+'S','SYNTH','USD',matched,'10.12','10.09','12','19','1.37'],
      [hk+'S','HK_SYNTH','HKD',matched,'20.30','20.15','300','400','3.45'],
    ] : [
      [us+'S','SYNTH','USD',matched,'10.01','10.00','10','17','1.25'],
      [hk+'S','HK_SYNTH','HKD',matched,'20.05','20.00','200','300','2.30'],
    ])
    await grid(1,source+' · '+(en ? 'Option contracts · Trading disabled' : '期权合约 · 交易禁用'),en ?
      ['Market','Contract','Currency','Contracts','Multiplier','Shares per contract','Total deliverable shares'] :
      ['市场','合约','币种','张数','乘数','每张交割股数','合计交割股数'],alternate ? [
      [us+'C','SYNTH-C10','USD','2','100','100','200'],
      [us+'P','SYNTH-P12A','USD','4','37','75','300'],
      [hk+'C','HK_SYNTH-C20','HKD','1','50','50','50'],
      [hk+'P','HK_SYNTH-P18A','HKD','2','40','60','120'],
    ] : [
      [us+'C','SYNTH-C10','USD','1','100','100','100'],
      [us+'P','SYNTH-P12A','USD','3','37','75','225'],
      [hk+'C','HK_SYNTH-C20','HKD','2','50','50','100'],
      [hk+'P','HK_SYNTH-P18A','HKD','3','40','60','180'],
    ])
  }
  return {panel,click,language,load,check,checkScope}
}

// Original service path. No substitution or second API client.
export async function exerciseReports(page,origin,shots) {
  const {panel,click,language,load,check} = await reportPanel(page,origin)
  const body = await load()
  assert.deepEqual([body.synthetic,body.connected,body.live_enabled,body.allow_options],[true,false,false,false])
  assert.deepEqual(body.sources.map(item => item.source),['IBKR','TIGER'])
  for (const {stocks} of body.sources) {
    assert.deepEqual(stocks.map(row => [row.contract_id,row.currency,row.match_status,row.limit_minor,
      row.fill_price_minor,row.filled_shares,row.position_shares,row.fee_minor]),[
      ['US-S','USD','MATCHED',1001,1000,10,17,125],
      ['HK-S','HKD','MATCHED',2005,2000,200,300,230],
    ])
  }
  async function verify(source,lang,width) {
    await check(source,lang === 'en')
    assert.equal(page.viewportSize().width,width)
    if (shots) {
      const file = join(shots,['service',source,lang,width].join('-')+'.png')
      writeFileSync(file,await panel.screenshot(),{flag:'wx',mode:0o600})
    }
  }
  await verify('IBKR','zh-CN',1280)
  await click('TIGER')
  await verify('TIGER','zh-CN',1280)
  await language('en')
  await verify('TIGER','en',1280)
  await click('IBKR')
  await verify('IBKR','en',1280)
  await click('TIGER')
  await check('TIGER',true)
  await page.setViewportSize({width:320,height:900})
  await verify('TIGER','en',320)
  await click('IBKR')
  await verify('IBKR','en',320)
  await language('zh-CN')
  await verify('IBKR','zh-CN',320)
  await click('TIGER')
  await verify('TIGER','zh-CN',320)
}
