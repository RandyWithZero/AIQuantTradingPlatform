import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {observePolling} from './navigation.browser.mjs'
import {readContracts} from './option-replay.mjs'
import {readState} from './state.mjs'

// #39 expectations adapted to the service response. Only tests read the QA
// ledger. Before balances come from the prior row, never from applying deltas.
function checkHistory(body) {
  const read = path => readFileSync(new URL('../../../'+path,import.meta.url),'utf8')
  const positions = JSON.parse(read('contracts/market-v2/examples.json'))
  const {stress} = JSON.parse(read('fixtures/synthetic/option-lifecycle/expected.json'))
  const reference = read('tests/acceptance/simulator/markets/vega.tsv')
    .trimEnd().split('\n').slice(1).map(line => line.split('\t'))
  assert.equal(reference.length,26)
  const contracts = readContracts(body)
  assert.deepEqual(contracts.map(c => c.contract_id),['US-C','US-P','HK-C','HK-P'])
  for (const mutate of [
    data => {data.live_enabled = true},
    data => {data.allow_options = true},
    data => {data.contracts[0].currency = 'HKD'},
    data => {data.contracts[2].events[2].target = 'US-C/2'},
    data => {data.contracts[3].terms.deliverable.contract_id = 'US-S'},
    data => {data.contracts[1].terms.multiplier = data.contracts[1].terms.deliverable.qty},
  ]) {
    const broken = structuredClone(body)
    mutate(broken)
    assert.throws(() => readContracts(broken),/invalid replay/)
  }
  for (const [index,c] of contracts.entries()) {
    const id = c.contract_id
    const history = JSON.parse(read('fixtures/synthetic/option-lifecycle/'+id+'.json'))
    const position = positions[id]
    assert.deepEqual(c.terms,position.binding.terms)
    assert.deepEqual([c.market,c.currency,c.contracts,c.side],
      [position.binding.market,position.binding.currency,position.qty,position.side])
    const rows = reference.filter(row => row[0] === id)
    assert.equal(rows.length,id.endsWith('-C') ? 4 : 9)
    assert.equal(c.events.length,rows.length)
    if (id.endsWith('-P')) {
      // Keep the reversal and remaining counts consistent, but leave two
      // contracts' worth of shares on a one-contract assignment.
      const broken = structuredClone(body)
      const events = broken.contracts[index].events
      events[3].qty = events[4].qty = 1
      events[3].remaining = 2
      assert.throws(() => readContracts(broken),/invalid replay/,id)
    }
    assert.deepEqual(c.stress,{
      contract_id:id,currency:c.currency,contracts:c.contracts,multiplier:c.terms.multiplier,
      shares_per_contract:c.terms.deliverable.qty,status:'OPTIONS_DISABLED',
      net_shares:Number(rows.at(-1)[10])-history.initial_shares,
      points:stress[id].map(([spot_minor,pnl_minor]) => ({spot_minor,pnl_minor})),
    })
    for (const change of [
      s => {s.status = 'ENABLED'}, s => {s.contracts++}, s => {s.multiplier++},
      s => {s.shares_per_contract++}, s => {s.points.reverse()},
      s => {s.points[1].pnl_minor = null}, s => {s.points[0].spot_minor = String(s.points[0].spot_minor)},
    ]) {
      const broken = structuredClone(body)
      change(broken.contracts[index].stress)
      assert.throws(() => readContracts(broken),/invalid replay/,id)
    }
    for (const [i,row] of rows.entries()) {
      const [,currency,event_id,kind,target,at,dc,ds,left,cash,shares] = row
      assert.equal(currency,c.currency)
      assert.equal(event_id,history.events[i].id)
      assert.deepEqual(c.events[i],{
        event_id,kind,at,qty:history.events[i].qty,target:target || null,
        reversed_by:kind === 'ASSIGNMENT' && i === 3 ? id+'/5' : null,
        remaining:Number(left),cash_before_minor:i ? Number(rows[i-1][9]) : history.initial_cash_minor,
        cash_delta_minor:Number(dc),cash_minor:Number(cash),
        shares_before:i ? Number(rows[i-1][10]) : history.initial_shares,
        shares_delta:Number(ds),shares:Number(shares),
      })
      const broken = structuredClone(body)
      const events = broken.contracts[index].events
      if (kind === 'ASSIGNMENT' || kind === 'EXERCISE' || kind === 'REVERSE') {
        events[i].remaining++
        assert.throws(() => readContracts(broken),/invalid replay/,event_id)
        events[i].remaining--

        // Keep every cash balance and both marks consistent with a wrong settlement.
        const shifted = structuredClone(body)
        const contract = shifted.contracts[index]
        contract.events[i].cash_delta_minor++
        contract.events[i].cash_minor++
        for (const later of contract.events.slice(i+1)) {
          later.cash_before_minor++
          later.cash_minor++
        }
        for (const point of contract.stress.points) point.pnl_minor++
        assert.throws(() => readContracts(shifted),/invalid replay/,event_id)
      }
      const [removed] = events.splice(i,1)
      assert.throws(() => readContracts(broken),/invalid replay/,event_id)
      events.splice(i,0,removed,removed)
      assert.throws(() => readContracts(broken),/invalid replay/,event_id)
    }
  }
}

const kinds = {
  POSITION:['开仓','Open position'],PENDING:['待确认','Pending confirmation'],
  CANCEL:['撤销待确认','Cancel pending'],EXERCISE:['行权','Exercise'],
  ASSIGNMENT:['指派','Assignment'],REVERSE:['冲回','Reversal'],
  OBSERVE:['观察','Observation'],EXPIRY:['到期','Expiry'],LAPSE:['失效核销','Lapse'],
}
const signed = value => value > 0 ? '+'+value : String(value)
const label = (market,en) => market === 'US' ? (en ? 'US options' : '美国期权') : (en ? 'HK options' : '香港期权')

function expectedCard(item,en) {
  const direction = item.side === 'BUY' ? (en ? 'Buy · Call' : '买入 · 看涨') : (en ? 'Sell · Put' : '卖出 · 看跌')
  const trio = en ? ['Before','Change','After'] : ['变动前','变动','变动后']
  const money = cents => (cents/100).toFixed(2).replace('-','−')
  const headers = en ? ['Stock price vs. strike','Price per share ('+item.currency+')','Contract P&L ('+item.currency+')'] :
    ['股价相对执行价','每股价格（'+item.currency+'）','合约损益（'+item.currency+'）']
  return {
    title:[label(item.market,en),item.contract_id,item.currency,direction].join(' · '),
    terms:en ? ['Initial contracts','Premium multiplier','Shares per contract','Net shares delivered'] :
      ['初始张数','权利金乘数','每张交割股数','交割净股数'],
    quantities:[item.contracts,item.terms.multiplier,item.terms.deliverable.qty,item.stress.net_shares].map(String),
    label:item.contract_id+' · '+(en ? 'Price stress scenarios' : '股价压力试算'),
    headers,
    points:item.stress.points.map(({spot_minor,pnl_minor},i) => ({
      labels:headers,values:[i ? '+10%' : '−10%',money(spot_minor),money(pnl_minor)],
    })),
    events:item.events.map(row => {
      const links = []
      if (row.reversed_by) links.push(en ? 'Reversed by '+row.reversed_by : '由 '+row.reversed_by+' 冲回')
      if (row.kind === 'CANCEL') links.push((en ? 'Cancels ' : '撤销 ')+row.target)
      if (row.kind === 'REVERSE') links.push((en ? 'Reverses ' : '冲回 ')+row.target)
      return {
        event:row.event_id+' '+kinds[row.kind][Number(en)],links,at:row.at,
        units:en ? ['Cash (cents)','Delivery (shares)'] : ['现金（分）','交割（股）'],
        fields:[en ? 'Contracts' : '事件张数',en ? 'Remaining' : '剩余张数',...trio,...trio],
        values:[row.qty,row.remaining,row.cash_before_minor,signed(row.cash_delta_minor),row.cash_minor,
          row.shares_before,signed(row.shares_delta),row.shares].map(String),
      }
    }),
  }
}

async function checkPanel(page,panel,market,en,body) {
  assert.equal(await page.locator('html').getAttribute('lang'),en ? 'en' : 'zh-CN')
  assert.equal(await panel.locator('[aria-pressed=true]').textContent(),label(market,en))
  const title = en ? 'Option event replay · Read only' : '期权事件回放 · 只读'
  const hint = en ?
    'Synthetic events only. Options trading disabled. Each contract starts separately. Event cash in local cents, times in UTC. Stress scenarios revalue only the net shares delivered in the historical replay. Results are excluded from simulator balances and strategy P&L.' :
    '仅合成事件，期权交易禁用。各合约独立起算，事件现金以本币分列示，时间为 UTC。压力试算仅重估历史交割净股，结果不计入模拟账户或策略盈亏。'
  assert.equal(await panel.locator('h2').textContent(),title)
  assert.equal(await panel.locator('.quiet').textContent(),hint)
  assert.equal(await panel.locator('button').count(),3)
  assert.equal(await panel.locator('form,input,select').count(),0)
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth))
  if (page.viewportSize().width === 1280) assert.ok(await panel.evaluate(node =>
    node.getBoundingClientRect().left === document.querySelector('#backtest').getBoundingClientRect().left))
  for (const code of ['USD','HKD']) {
    const account = page.locator('.book').filter({hasText:code})
    assert.deepEqual(await account.locator('dd').allTextContents(),['10000.00','0.00','0','0','—'])
  }
  assert.equal(await page.locator('.desk table,#broker-reports table,#backtest table').count(),0)
  const alert = panel.getByRole('alert')
  if (!body) {
    const error = en ? 'Replay unavailable or invalid. Both markets cleared.' : '回放不可用或数据无效，已清除两市结果。'
    assert.ok(await alert.isVisible())
    assert.equal(await alert.textContent(),error)
    assert.equal(await panel.locator('article,h3,li,dd,time,.event,table').count(),0)
    assert.equal(await panel.textContent(),[title,hint,en ? 'Load replay' : '读取回放',
      label('US',en),label('HK',en),error].join(''))
    return
  }
  assert.equal(await alert.count(),0)
  assert.equal(await panel.locator('table').count(),2)
  const cards = await panel.locator('article').evaluateAll(nodes => {
    const texts = (parent,selector) => Array.from(parent.querySelectorAll(selector),node => {
      if (!node.checkVisibility({opacityProperty:true,visibilityProperty:true}) ||
          node.clientWidth && node.scrollWidth > node.clientWidth) throw Error('Hidden or clipped '+selector)
      return node.textContent
    })
    return nodes.map(card => ({
      title:texts(card,'h3')[0],terms:texts(card,'.marks dt'),quantities:texts(card,'.marks dd'),
      label:card.querySelector('table').getAttribute('aria-label'),
      headers:Array.from(card.querySelectorAll('th'),node => node.textContent),
      points:Array.from(card.querySelectorAll('tbody tr'),row => ({
        labels:Array.from(row.cells,cell => cell.dataset.label),values:texts(row,'td span'),
      })),
      events:Array.from(card.querySelectorAll('li'),row => ({
        event:texts(row,'.event b,.event span').join(' '),links:texts(row,'.event p'),at:texts(row,'time')[0],
        units:texts(row,'.movement b'),fields:texts(row,'dt'),values:texts(row,'dd'),
      })),
    }))
  })
  assert.deepEqual(cards,body.contracts.filter(c => c.market === market).map(c => expectedCard(c,en)))
  if (market === 'US') assert.deepEqual(cards[0].points[1].values,['+10%','11.00','0.00'])
}

export async function exerciseOptionReplay(page,origin,market) {
  const other = market === 'US' ? 'HK' : 'US'
  const endpoint = origin+'/api/option-replay'
  const assets = new Set(['/','/app.js','/app.css'].map(path => origin+path))
  const faults = []
  const writes = []
  let next = null
  let reads = 0
  let served = 0
  page.on('pageerror',error => faults.push(error.name))
  page.on('request',request => {
    if (request.method() !== 'GET') writes.push(request.method()+' '+request.url())
  })
  await page.addInitScript(observePolling)
  await page.route('**/*',route => {
    const request = route.request()
    const url = request.url()
    if (request.method() === 'GET' && request.postData() === null) {
      if (assets.delete(url)) return route.continue()
      if (url === origin+'/api/state') {
        reads++
        return route.continue()
      }
      if (url === endpoint && next) {
        const reply = next
        next = null
        if (reply !== 'service') return route.fulfill(reply)
        served++
        if (served === 1) return route.continue()
      }
    }
    faults.push('unexpected request')
    return route.abort()
  })
  const [initial] = await Promise.all([page.waitForResponse(r => r.url() === origin+'/api/state'),page.goto(origin)])
  assert.equal(initial.status(),200)
  const baseline = readState(await initial.json())
  assert.equal(baseline.status,'PAUSED')
  for (const key of ['orders','fills','quotes','metrics','logs']) assert.deepEqual(baseline[key],[])
  const link = page.getByRole('link',{name:'期权回放',exact:true})
  await link.waitFor()
  await page.evaluate(() => {window.navReads.armed = true})
  await link.click()
  const panel = page.locator('#option-replay')
  const language = lang => page.locator('button[lang="'+lang+'"]').click()
  const select = (id,en) => panel.getByRole('button',{name:label(id,en),exact:true}).click()
  async function load(reply,valid) {
    assert.deepEqual(faults,[])
    next = reply
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === endpoint),
      panel.getByRole('button',{name:'读取回放',exact:true}).click(),
    ])
    assert.equal(next,null)
    assert.equal(response.status(),reply === 'service' ? 200 : reply.status)
    await panel.locator(valid ? 'article' : '[role=alert]').first().waitFor()
    return response.json()
  }
  assert.equal(await panel.locator('article').count(),0)
  await select(market,false)
  const body = await load('service',true)
  checkHistory(body)
  await checkPanel(page,panel,market,false,body)
  for (const width of [1280,320]) {
    await page.setViewportSize({width,height:900})
    for (const lang of ['zh-CN','en']) {
      const en = lang === 'en'
      await language(lang)
      await checkPanel(page,panel,market,en,body)
      await select(other,en)
      await checkPanel(page,panel,other,en,body)
      await select(market,en)
      await checkPanel(page,panel,market,en,body)
    }
  }
  await language('zh-CN')
  await checkPanel(page,panel,market,false,body)
  assert.deepEqual(faults,[])

  // Only this phase substitutes responses. Each edit starts from the one
  // real report. Re-establish a visible pair before each failure.
  const index = (id,right = 'P') => body.contracts.findIndex(c => c.contract_id === id+'-'+right)
  const changes = [
    data => data.contracts[index(other)].events.splice(4,1),
    data => {data.contracts[index(market)].events[4].target = market+'-P/6'},
    data => {data.contracts[index(other)].events[3].reversed_by = market+'-P/5'},
    data => {
      const row = data.contracts[index(other)].events[5]
      assert.deepEqual([row.event_id,row.kind,row.qty,row.shares_delta,row.remaining],
        [other+'-P/6','ASSIGNMENT',1,other === 'US' ? 75 : 60,2])
      row.qty = 2
    },
    data => {
      const row = data.contracts[index(other,'C')].events[3]
      assert.deepEqual([row.event_id,row.kind,row.qty],[other+'-C/4','EXERCISE',other === 'US' ? 1 : 2])
      row.qty++
    },
    data => {
      const {events,stress} = data.contracts[index(other,'C')]
      const row = events[3]
      assert.deepEqual([row.event_id,row.shares_delta,row.shares,stress.net_shares],[other+'-C/4',100,100,100])
      row.shares_delta = row.shares = stress.net_shares = 101
      for (const point of stress.points) point.pnl_minor += point.spot_minor
      assert.deepEqual(stress.points.map(p => p.pnl_minor),other === 'US' ? [-19100,1100] : [-26200,14200])
    },
    data => {delete data.contracts[index(market)].events[3].shares_delta},
    data => {
      const row = data.contracts[index('US')].events[4]
      assert.deepEqual([row.event_id,row.cash_delta_minor],['US-P/5',180000])
      row.cash_delta_minor = 179999
    },
    data => {
      const row = data.contracts[index('HK')].events[4]
      assert.deepEqual([row.event_id,row.shares_delta],['HK-P/5',-120])
      row.shares_delta = -119
    },
    data => {delete data.contracts[index(other)].stress},
    data => {data.contracts[index(market)].stress.points.pop()},
    data => {data.contracts[index(other)].stress.contract_id = market+'-P'},
    data => {data.contracts[index(market)].stress.currency = other+'D'},
    data => {data.contracts[index(other)].stress.net_shares++},
    data => {data.contracts[index(market)].stress.points[0].spot_minor++},
    data => {data.contracts[index(other)].stress.points[1].pnl_minor--},
    data => {data.contracts[0].stress.points[1].pnl_minor = 1}, // US-C high is exactly zero.
    null,
  ]
  for (const change of changes) {
    const json = change ? structuredClone(body) : {error:'OPTION_REPLAY_UNAVAILABLE'}
    if (change) change(json)
    await load({status:change ? 200 : 503,json},false)
    await checkPanel(page,panel,market,false)
    await language('en')
    await checkPanel(page,panel,market,true)
    await select(other,true)
    await checkPanel(page,panel,other,true)
    await language('zh-CN')
    await checkPanel(page,panel,other,false)
    await select(market,false)
    await checkPanel(page,panel,market,false)

    await load({status:200,json:body},true)
    await checkPanel(page,panel,market,false,body)
    await language('en')
    await checkPanel(page,panel,market,true,body)
    await select(other,true)
    await checkPanel(page,panel,other,true,body)
    await language('zh-CN')
    await checkPanel(page,panel,other,false,body)
    await select(market,false)
    await checkPanel(page,panel,market,false,body)
  }
  const poll = await page.waitForRequest(r => r.method() === 'GET' && r.url() === origin+'/api/state')
  const response = await poll.response()
  assert.equal(response?.status(),200)
  assert.deepEqual(readState(await response.json()),baseline)
  const stats = await page.evaluate(() => window.navReads)
  assert.equal(stats.intervals,1)
  assert.equal(stats.extra,0)
  assert.equal(stats.reads,reads)
  assert.equal(served,1)
  assert.equal(stats.fetches-stats.reads,1+2*changes.length)
  assert.deepEqual(writes,[])
  assert.deepEqual(faults,[])
}
