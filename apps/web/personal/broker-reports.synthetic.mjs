// Browser-only counterexamples. Never substitute the desk, state or account endpoints.
import assert from 'node:assert/strict'
import {reportPanel} from './broker-reports.browser.mjs'

function reports() {
  function stock(contract_id,instrument_id,currency,limit_minor,fill_price_minor,filled_shares,position_shares,fee_minor) {
    return {contract_id,instrument_id,currency,match_status:'MATCHED',limit_minor,fill_price_minor,
      filled_shares,position_shares,fee_minor}
  }
  function option(contract_id,instrument_id,currency,contracts,multiplier,shares_per_contract,deliverable_shares) {
    return {contract_id,instrument_id,currency,contracts,multiplier,shares_per_contract,deliverable_shares,
      status:'OPTIONS_DISABLED'}
  }
  return {synthetic:true,connected:false,live_enabled:false,allow_options:false,sources:[
    {source:'IBKR',stocks:[
      stock('US-S','SYNTH','USD',1001,1000,10,17,125),
      stock('HK-S','HK_SYNTH','HKD',2005,2000,200,300,230),
    ],options:[
      option('US-C','SYNTH-C10','USD',1,100,100,100),
      option('US-P','SYNTH-P12A','USD',3,37,75,225),
      option('HK-C','HK_SYNTH-C20','HKD',2,50,50,100),
      option('HK-P','HK_SYNTH-P18A','HKD',3,40,60,180),
    ]},
    {source:'TIGER',stocks:[
      stock('US-S','SYNTH','USD',1012,1009,12,19,137),
      stock('HK-S','HK_SYNTH','HKD',2030,2015,300,400,345),
    ],options:[
      option('US-C','SYNTH-C10','USD',2,100,100,200),
      option('US-P','SYNTH-P12A','USD',4,37,75,300),
      option('HK-C','HK_SYNTH-C20','HKD',1,50,50,50),
      option('HK-P','HK_SYNTH-P18A','HKD',2,40,60,120),
    ]},
  ]}
}

export async function installReportCases(page,origin) {
  let next = null
  await page.route('**/*',route => {
    const request = route.request()
    if (request.method() !== 'GET') return route.abort()
    if (['/','/app.js','/app.css','/api/state'].some(path => request.url() === origin+path))
      return route.continue()
    if (request.url() !== origin+'/api/broker-reports' || !next) return route.abort()
    const reply = next
    next = null
    return route.fulfill(reply)
  })

  return async function exercise(checkTraffic) {
    const {panel,load,click,language,check,checkScope} = await reportPanel(page,origin)
    let reads = 0
    async function reply(json,status = 200) {
      checkTraffic(reads)
      next = {status,json}
      assert.deepEqual(await load(status),json)
      assert.equal(next,null)
      reads++
      checkTraffic(reads)
    }
    async function visible(source,en) {
      await check(source,en,source === 'TIGER')
      checkTraffic(reads)
    }
    async function cleared(source,en) {
      const alert = panel.getByRole('alert')
      await alert.waitFor()
      await checkScope(source,en)
      assert.equal(await panel.locator('table,h3').count(),0)
      const message = en ? 'Reports unavailable. Both samples have been cleared.' : '回报不可用，已清除两个来源的样本。'
      assert.equal(await alert.textContent(),message)
      // Reject leftover values outside the tables, even if hidden.
      const expected = [
        en ? 'Synthetic broker reports · Read only' : '合成券商回报 · 只读',
        await panel.locator('.quiet').textContent(),
        en ? 'Load samples' : '读取样本','IBKR','TIGER',message,
      ]
      assert.equal(await panel.textContent(),expected.join(''))
      checkTraffic(reads)
    }

    async function restore(selected) {
      const other = selected === 'IBKR' ? 'TIGER' : 'IBKR'
      await reply(reports())
      await visible(selected,false)
      await click(other)
      await visible(other,false)
      await language('en')
      await visible(other,true)
      await click(selected)
      await visible(selected,true)
      await language('zh-CN')
      await visible(selected,false)
    }

    const missing = reports()
    delete missing.sources[1].options[3].shares_per_contract
    const wrongCurrency = reports()
    wrongCurrency.sources[0].stocks[0].currency = 'HKD'
    const misbound = reports()
    misbound.sources[1].stocks[0].instrument_id = 'HK_SYNTH'
    const usOver = reports()
    usOver.sources[0].stocks[0].fill_price_minor = 1002
    const hkOver = reports()
    hkOver.sources[1].stocks[1].fill_price_minor = 2035
    const unmatched = reports()
    unmatched.sources[0].stocks[1].match_status = 'UNMATCHED'
    await restore('IBKR')
    for (const [selected,bad,status] of [
      ['IBKR',missing,200],
      ['TIGER',wrongCurrency,200],
      ['IBKR',misbound,200],
      ['TIGER',usOver,200],
      ['IBKR',hkOver,200],
      ['TIGER',unmatched,200],
      ['IBKR',{error:'BROKER_REPORTS_UNAVAILABLE'},503],
    ]) {
      const other = selected === 'IBKR' ? 'TIGER' : 'IBKR'
      await visible(selected,false)
      await reply(bad,status)
      await cleared(selected,false)
      await click(other)
      await cleared(other,false)
      await click(selected)
      await cleared(selected,false)
      await language('en')
      await cleared(selected,true)
      await click(other)
      await cleared(other,true)
      await language('zh-CN')
      await cleared(other,false)
      await restore(other)
    }
  }
}
