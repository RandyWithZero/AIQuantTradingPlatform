import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import {mkdirSync, readFileSync} from 'node:fs'
import {join} from 'node:path'
import {chromium} from 'playwright-core'

const dist = new URL('../dist/',import.meta.url)
const costs = process.env.HUB_PROFILE === 'costs'
const costDetail = '.costs,.cost-note,.summary caption'
const dayModes = {
  original:['原始行情','Original'], corrected:['提前修订','Before cutoff'],
  'at-cutoff':['截止时修订','At cutoff'], late:['晚 1 毫秒','1 ms late'],
  settled:['已确认结算','Settlement confirmed'], unknown:['缺结算依据','Settlement unknown'],
}
const invalidDays = []
for (const market of ['US','HK']) {
  for (const mode of ['settled','unknown']) {
    for (const book of ['strategy','hold']) {
      invalidDays.push({market,mode,book,file:['day',market,mode,book].join('-')+'.html'})
    }
  }
}
const metrics = ['net','fills','buy','sell','total','turnover','spread','slippage',
  'fees','shares','drawdown','peak','trough']
const invalidGrids = ['US','HK'].flatMap(market => ['full','gap'].map(mode =>
  ({market,mode,file:'mixed-'+market+'-'+mode+'.html'})))
if (costs) {
  for (const tier of [0,1,2]) invalidGrids.push({market:'US',mode:'gap',tier,file:'extra-US-'+tier+'.html'})
}
const invalidEquities = []
for (const market of ['US','HK']) {
  for (const book of ['strategy','hold']) {
    for (const [mode,indices] of [['missing',[4,5,6,7]],['late',[4,5]]]) {
      for (const index of indices) {
        invalidEquities.push({market,book,mode,index,file:['equity',market,book,mode,index].join('-')+'.html'})
      }
    }
  }
}
const invalidCloses = []
for (const market of ['US','HK']) {
  const modes = ['at','after','new-at','new-after']
  if (market === 'HK') modes.push('afternoon')
  for (const mode of modes) {
    for (const field of ['reason','equity']) {
      const books = field === 'reason' ? ['strategy','hold','both'] : ['strategy','hold']
      for (const book of books) {
        invalidCloses.push({market,mode,book,field,file:['close',market,mode,book,field].join('-')+'.html'})
      }
    }
  }
}
const comparisons = ['drift','float','incomplete','not-run']
const allowed = new Set(['index.html','skipped.html','app.css','app.js',...invalidGrids.map(c => c.file),
  ...comparisons.map(c => 'comparison-'+c+'.html'),
  ...invalidEquities.map(c => c.file),...invalidCloses.map(c => c.file),...invalidDays.map(c => c.file)]
  .map(path => new URL(path,dist).href))
const titles = {
  backtest:['股票回测','Stock backtest'],
  overnight:['跨日股票回测','Overnight stock backtest'],
  option_replay:['期权事件回放','Option event replay'],
}
const originals = {}
const sessions = {half_day:['股票半日市','Half-day stocks'],split:['股票拆股','Stock split']}
for (const kind of Object.keys(sessions)) {
  originals[kind] = JSON.parse(readFileSync(new URL('../../../'+kind+'/report.json',import.meta.url),'utf8'))
}
for (const name of Object.keys(titles)) {
  const file = new URL('../../../'+name+'/apps/web/dist/'+name+'/index.html',import.meta.url)
  originals[name] = JSON.parse(readFileSync(file,'utf8').split('type="application/json">')[1].split('</script>')[0])
}
const shots = process.env.HUB_SHOTS
if (shots) mkdirSync(shots)

async function suite(browser,width,firstRoute) {
  const context = await browser.newContext({viewport:{width,height:900}})
  const page = await context.newPage()
  const errors = []
  let requests = 0
  page.on('request', r => {
    requests++
    if (!allowed.has(r.url().split('#')[0]) || r.method() !== 'GET') errors.push(r.resourceType())
  })
  page.on('websocket', () => errors.push('socket'))
  page.on('pageerror', error => errors.push(error.message))
  page.on('console', msg => { if (msg.type() === 'error') errors.push(msg.text()) })
  const find = selector => page.locator(selector)
  const click = selector => find(selector).click()
  const text = selector => find(selector).textContent()
  const cells = selector => find(selector).allTextContents()
  async function layout() {
    assert.deepEqual(await page.evaluate(() => {
      const bad = []
      if (document.documentElement.scrollWidth > innerWidth) bad.push('document')
      const details = '.event, .event time, .event p, .movement, .quantities, .option_replay dd, .strategy dd, .replay-check, .replay-check [data-check]'
      for (const el of document.querySelectorAll('button, h1, h2, td, th, .notice, .jump a, .return span, #cost-label, .cost-note, '+details)) {
        const r = el.getBoundingClientRect()
        if (!r.width || !r.height || r.left < -1 || r.right > innerWidth+1 ||
            el.scrollWidth > el.clientWidth+1) bad.push(el.tagName)
      }
      return bad
    }),[])
    assert.deepEqual(errors,[])
  }
  async function capture(id) {
    if (shots) await page.screenshot({path:join(shots,width+'-'+id+'.png'),fullPage:true})
  }
  async function language(en) {
    const lang = en ? 'en' : 'zh-CN'
    await click('.languages [lang="'+lang+'"]')
    await find('html[lang="'+lang+'"] .languages [lang="'+lang+'"][aria-pressed=true]').waitFor()
  }
  async function menu(en) {
    await find('.picker').waitFor()
    assert.equal(await find('.replay-check').count(),0)
    assert.equal(await text('h1'),en ? 'Offline reports' : '离线报告')
    assert.equal(await text('.view'),en ? 'View report →' : '查看报告 →')
    assert.deepEqual(await cells('legend'),en ? ['Market','Report type'] : ['市场','报告品种'])
    assert.deepEqual(await cells('[data-market]'),en ? ['US market USD','Hong Kong market HKD']
      : ['美国市场 USD','香港市场 HKD'])
    assert.deepEqual(await cells('[data-product]'),en ? [
      'Single-day stocksRevisions, fills and delisting',
      costs ? 'Overnight stocksThree cost levels, equity and drawdown' : 'Overnight stocksNine observations and drawdown',
      'Option replayCall and put event histories',
      'Half-day stocksEarly close and later fills',
      'Stock splitShares and cash across the split',
    ] : ['单日股票修订时点、成交与退市结算',costs ? '跨日股票三档成本、权益与最大回撤' : '跨日股票九点权益与最大回撤',
      '期权回放看涨、看跌合约的事件明细','股票半日市提前收市与后续成交','股票拆股拆股前后股数与现金'])
    assert.equal(await find(costDetail).count(),0)
    assert.equal(await find('[data-state],.notice,section,table,ol,.scenarios,.jump,time,footer,.settlement,.delist-options').count(),0)
    assert.doesNotMatch(await text('#app'),/\d|(?:US|HK)-[CPS]\b/)
    await layout()
  }
  async function open(market,kind,state) {
    await click('[data-market="'+market+'"]')
    await click('[data-product="'+kind+'"]')
    await click('.view')
    await find('[data-state="'+state+'"]').waitFor()
    assert.equal(new URL(page.url()).hash,'#'+market+'/'+kind)
    await layout()
  }
  async function back(market,kind,en) {
    assert.equal(await text('.return button'),en ? '← Back to reports' : '← 返回报告列表')
    await click('.return button')
    await menu(en)
    assert.equal(await find('[data-market][aria-pressed=true]').getAttribute('data-market'),market)
    assert.equal(await find('[data-product][aria-pressed=true]').getAttribute('data-product'),kind)
  }
  async function empty(en,state) {
    await find('[data-state="'+state+'"]').waitFor()
    assert.equal(await find('.replay-check').count(),0)
    const labels = state === 'skipped' ? ['未运行','Not run'] : ['报告缺失或无效','Report missing or invalid']
    assert.equal(await text('.notice'),labels[Number(en)])
    assert.equal(await find(costDetail).count(),0)
    assert.equal(await find('section,table,ol,.scenarios,.jump,time,.explanation,footer,dd,.settlement,.delist-options').count(),0)
    assert.doesNotMatch(await text('#app'),/\d|(?:US|HK)-[CPS]\b/)
    await layout()
  }
  async function costTable(en,mode,cost,legs) {
    const label = en ? 'Cost multiplier' : '成本倍数'
    assert.equal(await text('#cost-label'),label)
    assert.equal(await text('.summary caption'),label+' · '+cost+'×')
    assert.deepEqual(await cells('.costs button'),['0×','1×','2×'])
    assert.deepEqual(await cells('.costs [aria-pressed=true]'),[cost+'×'])
    assert.deepEqual(await cells('.scenarios [aria-pressed=true]'),[
      mode === 'gap' ? (en ? 'Missing opening quote' : '缺开盘价') : (en ? 'Complete quotes' : '正常行情'),
    ])
    assert.deepEqual(await cells('.summary thead th'),en ? ['Metric','Strategy','Buy & hold'] : ['指标','策略','买入持有'])
    const rows = await find('.summary tbody tr').evaluateAll(list => list.map(row => [
      row.dataset.metric,...Array.from(row.cells).slice(1).map(td => td.querySelector('time')?.dateTime ?? td.textContent),
    ]))
    assert.deepEqual(rows,metrics.map(key => [key,...legs.map(leg => String(leg[key]))]))
    assert.deepEqual(await find('.points tbody tr').evaluateAll(list => list.map(row =>
      [row.dataset.event,row.querySelector('time').dateTime])),legs[0].points.map(p => [p.id,p.at]))
    if (cost === 0) {
      for (const leg of legs) assert.deepEqual([leg.spread,leg.slippage,leg.fees],['0.00','0.00','0.00'])
    }
  }
  async function checkDay(market,mode,en,pair) {
    const lang = en ? 'en' : 'zh-CN'
    assert.equal(await find('html').getAttribute('lang'),lang)
    assert.equal(await find('.languages [aria-pressed=true]').getAttribute('lang'),lang)
    assert.deepEqual(await cells('.scenarios button,.delist-options button'),
      Object.values(dayModes).map(labels => labels[Number(en)]))
    assert.deepEqual(await cells('main button[aria-pressed=true]'),[dayModes[mode][Number(en)]])
    assert.doesNotMatch(await text('#app'),market === 'US' ? /HKD|HK-S/ : /USD|US-S/)
    if (mode !== 'settled' && mode !== 'unknown') {
      assert.equal(await find('.settlement,.outcome,.comparison,.timeline').count(),0)
      assert.deepEqual(await cells('.basis b'),[pair.basis.join(' / ')])
      assert.deepEqual(await cells('.strategy .marks dd'),pair.strategy.marks)
      assert.deepEqual(await cells('.basis time'),[originals.backtest.markets[market+'-S'].cutoff,pair.available].filter(Boolean))
      assert.deepEqual(await cells('.strategy .fill time'),pair.strategy.fills.map(f => f.at))
      assert.equal(await find('.points,.explanation').count(),0)
      return
    }
    const pending = mode === 'unknown'
    const legs = [pair.strategy,pair.hold]
    assert.equal(await find('.strategy,.basis,details,.fill,.points').count(),0)
    assert.equal(await find('.settlement').getAttribute('data-case'),mode)
    const content = await text('#app')
    const paid = originals.backtest.markets[market+'-S'].scenarios.settled
    if (pending) {
      for (const value of [paid.strategy.net,paid.strategy.equity,paid.strategy.credit])
        assert.equal(content.includes(value),false)
      assert.doesNotMatch(content,/Settlement credited once|结算款已到账一次/)
    } else {
      assert.doesNotMatch(content,/\bNA\b|Holdings pending verification|持仓待核/)
    }
    assert.equal(await text('.outcome > b'),pending
      ? (en ? 'Holdings pending verification' : '持仓待核')
      : (en ? 'Settlement credited once' : '结算款已到账一次'))
    assert.deepEqual(await cells('.settlement table:first-of-type thead th'),
      en ? ['Metric','Strategy','Buy & hold'] : ['指标','策略','买入持有'])
    assert.equal(await text('.outcome span b'),pair.price)
    assert.equal(await text('.comparison b'),pair.comparison)
    assert.equal(pair.comparison,pending ? 'NA' : '0.00')
    assert.equal(pair.price === 'NA',pending)
    for (const key of ['equity','net','credit','cash','shares','pending','fees','drawdown','initial','quantity','buyPrice'])
      assert.deepEqual(await cells('[data-metric="'+key+'"] td'),legs.map(l => String(l[key])))
    for (const leg of legs) {
      assert.equal(leg.net,pending ? 'NA' : market === 'US' ? '-211.20' : '-211.00')
      assert.equal(leg.pending,pending ? (market === 'US' ? 10 : 100) : 0)
      assert.equal(leg.shares,leg.pending)
      for (const key of ['equity','credit','drawdown']) assert.equal(leg[key] === 'NA',pending)
    }
    assert.deepEqual(await cells('.timeline time'),pair.strategy.points.map(p => p.at))
    assert.deepEqual(await cells('.timeline td'),pair.strategy.points.flatMap((_,i) =>
      legs.map(l => l.points[i].equity)))
  }
  async function ready(market,kind,en,mode=kind === 'backtest' ? 'original' : 'full',cost=1) {
    if (kind !== 'overnight') assert.equal(await find('.replay-check').count(),0)
    const options = kind === 'option_replay'
    const tiered = costs && kind === 'overnight'
    if (!tiered) assert.equal(await find(costDetail).count(),0)
    if (kind !== 'backtest') assert.equal(await find('.settlement,.delist-options').count(),0)
    assert.equal(new URL(page.url()).hash,'#'+market+'/'+kind)
    assert.equal((await text('#app')).includes(market === 'US' ? 'HKD' : 'USD'),false)
    const ids = options ? [market+'-C',market+'-P'] : [market+'-S']
    assert.equal(await text('h1'),titles[kind][Number(en)])
    assert.deepEqual(await find('section').evaluateAll(rows => rows.map(r => r.id)),ids)
    assert.deepEqual(await cells('h2 span'),ids.map(() => market === 'US' ? 'USD' : 'HKD'))
    assert.equal(await find('.notice,.error').count(),0)
    const data = originals[kind]
    if (options) {
      assert.equal(await find('table,.scenarios,.strategy,.basis,.session,.points').count(),0)
      assert.doesNotMatch(await text('#app'),market === 'US' ? /HK-[CP]|US-S/ : /US-[CP]|HK-S/)
      const contracts = data.contracts.filter(c => c.market === market)
      assert.deepEqual(await cells('.event b'),contracts.flatMap(c => c.events.map(row => row.event_id)))
      assert.deepEqual(await cells('.reversal .event span'),[en ? 'Reversal' : '冲回'])
      const signed = n => n > 0 ? '+'+n : String(n)
      for (const contract of contracts) {
        const prefix = '#'+contract.contract_id+' '
        const rows = contract.events
        assert.deepEqual(await cells(prefix+'.movement b'),rows.flatMap(() =>
          en ? ['Cash (cents)','Delivery (shares)'] : ['现金（分）','交割（股）']))
        assert.deepEqual(await cells(prefix+'.event time'),rows.map(row => row.at))
        assert.deepEqual(await cells(prefix+'.quantities dd'),rows.flatMap(row =>
          [String(row.qty),String(row.remaining)]))
        assert.deepEqual(await cells(prefix+'.movement dd'),rows.flatMap(row => [
          String(row.cash_before_minor),signed(row.cash_delta_minor),String(row.cash_minor),
          String(row.shares_before),signed(row.shares_delta),String(row.shares),
        ]))
        const relations = rows.map(row => {
          if (row.reversed_by) return en ? 'Reversed by '+row.reversed_by : '由 '+row.reversed_by+' 冲回'
          if (row.kind === 'REVERSE') return (en ? 'Reverses ' : '冲回 ')+row.target
          if (row.kind === 'CANCEL') return (en ? 'Cancels ' : '撤销 ')+row.target
          return null
        })
        if (costs) {
          assert.deepEqual(await find(prefix+'.event').evaluateAll(events =>
            events.map(event => event.querySelector('p')?.textContent ?? null)),relations)
        } else {
          assert.deepEqual(await cells(prefix+'.marks dd'),
            [contract.contracts,contract.terms.multiplier,contract.terms.deliverable.qty].map(String))
          assert.deepEqual(await find(prefix+'.event').evaluateAll(events => events.map(event => ({
            id:event.querySelector('b')?.textContent,
            paragraphs:Array.from(event.querySelectorAll('p'),p => p.textContent),
          }))),rows.map((row,i) => ({
            id:row.event_id,
            paragraphs:relations[i] === null ? [] : [relations[i]],
          })))
        }
      }
      // Keep first-open and reload samples free of contract jumps.
      if (!firstRoute) {
        await find('.jump a').last().click()
        assert.equal(await page.evaluate(() => document.activeElement.id),market+'-P-heading')
        assert.equal(new URL(page.url()).hash,'#'+market+'/'+kind)
      }
    } else {
      assert.equal(await find('.jump,.event,.movement,.quantities,.reversal').count(),0)
      assert.doesNotMatch(await text('#app'),/(US|HK)-[CP]\b/)
      const scenario = data.markets[ids[0]].scenarios[mode]
      const pair = tiered ? scenario[cost] : scenario
      const legs = [pair.strategy,pair.hold]
      if (tiered) await costTable(en,mode,cost,legs)
      assert.deepEqual(await cells('[data-metric="net"] td'),legs.map(l => l.net ?? '—'))
      if (kind === 'overnight') {
        const gap = mode === 'gap'
        const label = en ? 'Replay comparison' : '回放一致性'
        assert.equal(await text('.replay-check strong'),label+' · '+cost+'×')
        if (cost !== 1) {
          assert.equal(await find('[data-check]').count(),0)
          assert.deepEqual(await cells('.replay-check p'),[en ? 'Not compared at this cost' : '此成本档未比较'])
        } else {
          assert.deepEqual(await cells('[data-check] b'),en ? ['Strategy','Buy & hold'] : ['策略','买入持有'])
          assert.deepEqual(await cells('[data-check=match] span'),Array(2).fill(en ? 'All 9 points match' : '九点全部一致'))
          assert.equal((await text('.replay-check')).includes('MISSING'),gap)
          assert.equal((await text('.replay-check')).includes('NA'),gap)
        }
        for (const leg of legs) {
          assert.equal(leg.points.length,9)
          assert.equal(leg.points[4].equity === 'NA',gap)
        }
        assert.deepEqual(await cells('.points td b'),pair.strategy.points.flatMap((_,i) =>
          legs.map(l => l.points[i].equity)))
        assert.deepEqual(await cells('.points td small span'),pair.strategy.points.flatMap((_,i) =>
          legs.map(l => l.points[i].fees)))
        assert.deepEqual(await cells('.gap td b'),gap ? ['NA','NA'] : [])
        if (gap) {
          for (const leg of legs) assert.ok(leg.points.slice(5).every(p => p.equity !== 'NA'))
          assert.equal(await text('.scenarios [aria-pressed=true]'),en ? 'Missing opening quote' : '缺开盘价')
          for (const key of ['drawdown','peak','trough'])
            assert.deepEqual(await cells('[data-metric="'+key+'"] td'),['NA','NA'])
        }
      } else {
        await checkDay(market,mode,en,pair)
      }
    }
    await layout()
  }

  async function splitWindow(legs,mode,en) {
    const points = legs[0].points
    assert.deepEqual(await cells('.window h3'),en ? ['Before split','At effective time'] : ['拆股前','拆股生效时'])
    assert.deepEqual(await cells('.window time'),[points[3].at,points[4].at])
    for (const key of ['shares','cash','equity']) {
      assert.deepEqual(await cells('.window [data-metric="'+key+'"] td'),
        [3,4].flatMap(i => legs.map(l => String(l.points[i][key]))))
    }
    for (const key of ['raw','unitCost','research']) {
      assert.deepEqual(await cells('.observation [data-metric="'+key+'"] td'),points.flatMap((_,i) =>
        legs.map(l => key === 'research' ? l.points[i].research.join(' · ') || 'NA' : l.points[i][key])))
    }
    const changed = mode === 'confirmed' ? [4] : mode === 'late' ? [5] : []
    const gaps = mode === 'confirmed' ? [] : mode === 'late' ? [4] : [4,5,6,7]
    const ids = selector => find(selector).evaluateAll(list => list.map(n => n.closest('[data-event]').dataset.event))
    assert.deepEqual(await ids('.adjustment'),changed.map(i => points[i].id))
    assert.deepEqual(await ids('.observation .status'),gaps.map(i => points[i].id))
    assert.deepEqual(await cells('.observation .status'),gaps.map(() =>
      (en ? 'Split unconfirmed' : '拆股未确认')+' · SPLIT_UNCONFIRMED'))
    assert.deepEqual(await cells('.observation .basis:not(:has(time))'),
      points.filter(p => p.notice).map(p => (en ? 'Notice' : '拆股公告')+' · '+p.notice))
    for (const leg of legs) {
      assert.equal(leg.net === 'NA',mode === 'missing')
      for (const i of gaps) assert.equal(leg.points[i].equity,'NA')
    }
    assert.equal(await find('.scope time').count(),0)
  }

  function sessionInspector(market,kind) {
    const route = market+'-S'
    const stock = originals[kind].markets[route]
    const cases = Object.keys(stock.scenarios)
    async function inspect(mode,english) {
      assert.equal(await find('.settlement,.delist-options').count(),0)
      const pair = stock.scenarios[mode]
      const legs = [pair.strategy,pair.hold]
      const points = legs[0].points
      assert.equal(await text('h1'),sessions[kind][Number(english)])
      assert.equal(await find('section').getAttribute('id'),route)
      assert.equal(await text('h2 span'),stock.currency)
      assert.doesNotMatch(await text('#app'),market === 'US' ? /HKD|HK-S/ : /USD|US-S/)
      assert.equal(await find(costDetail).count(),0)
      assert.deepEqual(await find('[data-case]').evaluateAll(list => list.map(n => n.dataset.case)),cases)
      assert.equal(await find('[data-case][aria-pressed=true]').getAttribute('data-case'),mode)
      const label = await text('[data-case][aria-pressed=true]')
      assert.equal(await text('h2'),route+' · '+label+stock.currency)
      assert.equal(/[\u4e00-\u9fff]/.test(label),!english)
      assert.deepEqual(await cells('section > table thead th'),english ?
        ['Metric','Strategy','Buy & hold'] : ['指标','策略','买入持有'])
      for (const key of ['net','fills'])
        assert.deepEqual(await cells('[data-metric="'+key+'"] td'),legs.map(l => String(l[key])))
      assert.deepEqual(await find('[data-event]').evaluateAll(list => list.map(n => n.dataset.event)),
        points.map(p => p.id))
      assert.deepEqual(await cells('.observation time'),points.flatMap(p => [p.at,p.source]))
      for (const key of ['cash','shares','fees','equity','target','fill']) {
        assert.deepEqual(await cells('.observation [data-metric="'+key+'"] td'),
          points.flatMap((_,i) => legs.map(l => String(l.points[i][key] ?? '—'))))
      }
      if (kind === 'split') {
        await splitWindow(legs,mode,english)
        return layout()
      }
      assert.equal(await find('.window,.adjustment,[data-metric="raw"]').count(),0)
      assert.equal(await text('.scope time'),stock.close)
      const closed = ['at','after','new-at','new-after','afternoon'].includes(mode)
      assert.deepEqual(await cells('.observation .status'),closed ?
        [(english ? 'Session closed' : '已收市')+' · SESSION_CLOSED'] : [])
      for (const leg of legs) {
        assert.equal(leg.points.length,mode === 'no-slot' ? 3 : 4)
        for (const [i,p] of leg.points.entries()) {
          const gap = closed && i === 2
          assert.equal(p.reason,gap ? 'SESSION_CLOSED' : null)
          assert.equal(p.equity === 'NA',gap)
        }
        assert.equal(leg.points.at(-1).fill,null)
        if (mode === 'before') assert.notEqual(leg.points[2].fill,null)
        else assert.ok(leg.points.every(p => p.fees === '0.00' && p.fill === null))
      }
      await layout()
    }
    return {inspect,cases,route}
  }
  async function sessionSwitches(market,kind,en) {
    const {inspect,cases,route} = sessionInspector(market,kind)
    const choose = mode => click('[data-case="'+mode+'"]')
    await open(market,kind,'ready')
    assert.equal(cases[0],kind === 'half_day' ? 'before' : 'confirmed')
    await inspect(cases[0],en)
    await capture([en ? 'en' : 'zh',market,kind,cases[0]].join('-'))
    for (const mode of cases.slice(1)) {
      await choose(mode)
      await inspect(mode,en)
      await language(!en)
      await inspect(mode,!en)
      await language(en)
      await inspect(mode,en)
    }
    await choose(cases[0])
    await inspect(cases[0],en)
    await choose(cases.at(-1))
    await inspect(cases.at(-1),en)
    await back(market,kind,en)
    await open(market,kind,'ready')
    await inspect(cases[0],en)
    const raw = await text('script#'+kind)
    await find('script#'+kind).evaluate(node => { node.textContent = '' })
    await choose(cases[1])
    await empty(en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await language(!en)
    await empty(!en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await find('script#'+kind).evaluate((node,value) => { node.textContent = value },raw)
    await language(en)
    await back(market,kind,en)
    // Even with a matching digest, a misplaced sibling book must not render.
    const manifest = await text('script#plan')
    const misplaced = JSON.parse(raw)
    const scenarios = misplaced.markets[route].scenarios
    scenarios[cases[0]].hold = scenarios[cases[1]].hold
    const altered = JSON.stringify(misplaced)
    const digest = createHash('sha256').update(altered).digest('hex')
    await find('script#'+kind).evaluate((node,{altered,digest}) => {
      node.textContent = altered
      const plan = document.getElementById('plan')
      plan.textContent = JSON.stringify({...JSON.parse(plan.textContent),[node.id]:digest})
    },{altered,digest})
    await open(market,kind,'missing')
    await empty(en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await back(market,kind,en)
    await find('script#'+kind).evaluate((node,{raw,manifest}) => {
      node.textContent = raw
      document.getElementById('plan').textContent = manifest
    },{raw,manifest})
  }

  const chooseDay = (mode,en) => page.getByRole('button',{name:dayModes[mode][Number(en)],exact:true}).click()
  async function daySwitches(market,en,id) {
    for (const mode of ['corrected','at-cutoff','late','original','settled','unknown']) {
      await chooseDay(mode,en)
      await ready(market,'backtest',en,mode)
      if (mode === 'settled' || mode === 'unknown') {
        await capture(id+'-'+mode)
        await language(!en)
        await ready(market,'backtest',!en,mode)
        await language(en)
        await ready(market,'backtest',en,mode)
      }
    }
    // Leave pending shares behind, check the peer's loss, then re-enter.
    await back(market,'backtest',en)
    const peer = market === 'US' ? 'HK' : 'US'
    await open(peer,'backtest','ready')
    await ready(peer,'backtest',en)
    await chooseDay('settled',en)
    await ready(peer,'backtest',en,'settled')
    await capture(id+'-to-'+peer+'-settled')
    await back(peer,'backtest',en)
    await open(market,'backtest','ready')
    await ready(market,'backtest',en)
    await chooseDay('settled',en)
    await ready(market,'backtest',en,'settled')
    await chooseDay('unknown',en)
    await ready(market,'backtest',en,'unknown')
    assert.equal(await page.evaluate(() => localStorage.getItem('quantlab.language')),en ? 'en' : 'zh-CN')
  }

  async function staleDay(market,en) {
    const slot = find('script#backtest')
    const raw = await slot.textContent()
    for (const next of ['unknown','settled','language']) {
      const mode = next === 'settled' ? 'unknown' : 'settled'
      await open(market,'backtest','ready')
      await chooseDay(mode,en)
      await ready(market,'backtest',en,mode)
      const damaged = JSON.parse(raw)
      delete damaged.markets[market+'-S'].scenarios[mode].hold
      await slot.evaluate((node,value) => { node.textContent = value },JSON.stringify(damaged))
      if (next === 'language') await language(!en)
      else await chooseDay(next,en)
      await empty(next === 'language' ? !en : en,'missing')
      assert.doesNotMatch(await text('#app'),/\d|SETTLEMENT_UNKNOWN|持仓待核|Holdings pending verification/)
      assert.equal(new URL(page.url()).hash,'#'+market+'/backtest')
      await slot.evaluate((node,value) => { node.textContent = value },raw)
      await language(en)
      await empty(en,'missing')
      await back(market,'backtest',en)
    }
    await open(market,'backtest','ready')
    await ready(market,'backtest',en)
    await chooseDay('unknown',en)
    await ready(market,'backtest',en,'unknown')
    await back(market,'backtest',en)
  }

  async function overnightSwitches(market,en,id) {
    const kind = 'overnight'
    const tier = async (mode,cost) => {
      await page.getByRole('button',{name:cost+'×',exact:true}).click()
      await ready(market,kind,en,mode,cost)
    }
    // Start on full/1×. Exercise both directions without losing the other control.
    if (costs) {
      await tier('full',0)
      await tier('full',2)
    }
    const cost = costs ? 2 : 1
    await page.getByRole('button',{name:en ? 'Missing opening quote' : '缺开盘价',exact:true}).click()
    await ready(market,kind,en,'gap',cost)
    await capture(id+(costs ? '-gap-2x' : '-gap'))
    await language(!en)
    await ready(market,kind,!en,'gap',cost)
    await language(en)
    await ready(market,kind,en,'gap',cost)
    if (!costs) return
    await tier('gap',0)
    await tier('gap',1)
    await language(!en)
    await ready(market,kind,!en,'gap',1)
    await language(en)
    await ready(market,kind,en,'gap',1)
    await tier('gap',2)
    await back(market,kind,en)
    const other = market === 'US' ? 'HK' : 'US'
    await open(other,kind,'ready')
    await ready(other,kind,en,'full',1)
    await page.getByRole('button',{name:'0×',exact:true}).click()
    await ready(other,kind,en,'full',0)
    await back(other,kind,en)
    // Return to the original market without retaining the other market's tier.
    await open(market,kind,'ready')
    await ready(market,kind,en,'full',1)
  }

  async function staleScenario(market,kind,en,fault) {
    const remove = fault === 'remove-slot'
    const day = kind === 'backtest'
    const original = day ? ['原始行情','Original'] : ['正常行情','Complete quotes']
    const alternate = day ? ['提前修订','Before cutoff'] : ['缺开盘价','Missing opening quote']
    const select = labels => page.getByRole('button',{name:labels[Number(en)],exact:true}).click()
    await open(market,kind,'ready')
    await ready(market,kind,en)
    if (!remove) {
      await select(alternate)
      await ready(market,kind,en,day ? 'corrected' : 'gap')
    }
    assert.ok((await cells('[data-metric="net"] td')).some(v => /\d/.test(v)))
    assert.ok((await cells('section time')).some(v => /\d/.test(v)))
    const before = page.url()
    await find('script#'+kind).evaluate((node,{route,fault}) => {
      const raw = node.textContent
      window.restoreReportSlot = () => {
        node.textContent = raw
        if (!node.isConnected) document.body.append(node)
      }
      if (fault === 'remove-slot') return node.remove()
      const data = JSON.parse(raw)
      if (fault === 'remove-hold') delete data.markets[route].scenarios.gap[2].hold
      else delete data.markets[route]
      node.textContent = JSON.stringify(data)
    },{route:market+'-S',fault})
    if (fault === 'remove-hold') await select(['2×','2×'])
    else await select(remove ? alternate : original)
    await empty(en,'missing')
    assert.equal(page.url(),before)
    // The missing view contains no digits. Also catch orphan amounts or
    // timestamps left outside their original table or time element.
    assert.equal(/\d/.test(await text('#app')),false)
    await page.evaluate(() => {
      window.restoreReportSlot()
      delete window.restoreReportSlot
    })
    await back(market,kind,en)
  }

  async function checkCloseFirstLoad({market,mode,book,field,file}) {
    await page.goto(new URL(file+'#'+market+'/half_day',dist).href)
    const before = requests
    const raw = await text('script#half_day')
    assert.equal(JSON.parse(await text('script#plan')).half_day,createHash('sha256').update(raw).digest('hex'))
    const report = JSON.parse(raw)
    const pair = report.markets[market+'-S'].scenarios[mode]
    const names = book === 'both' ? ['strategy','hold'] : [book]
    for (const name of names) {
      const point = pair[name].points[2]
      assert.equal(point[field],field === 'reason' ? null : '0.00',file)
      point[field] = field === 'reason' ? 'SESSION_CLOSED' : 'NA'
    }
    assert.deepEqual(report,originals.half_day,file)
    await rejectedSession(file,before)
  }

  async function checkSplitFirstLoad({market,book,mode,index,file}) {
    await page.goto(new URL(file+'#'+market+'/split',dist).href)
    const before = requests
    const raw = await text('script#split')
    assert.equal(JSON.parse(await text('script#plan')).split,createHash('sha256').update(raw).digest('hex'))
    const report = JSON.parse(raw)
    const point = data => data.markets[market+'-S'].scenarios[mode][book].points[index]
    const original = point(originals.split)
    const recovered = mode === 'late' && index === 5
    assert.equal(original.reason,recovered ? null : 'SPLIT_UNCONFIRMED')
    assert.equal(original.equity === 'NA',!recovered)
    assert.equal(point(report).equity,recovered ? 'NA' : '0.00')
    point(report).equity = original.equity
    assert.deepEqual(report,originals.split)
    await rejectedSession(file,before)
  }

  async function rejectedSession(file,before) {
    await find('[data-state=missing],[data-state=ready]').waitFor()
    assert.equal(await find('[data-state]').getAttribute('data-state'),'missing',file)
    const en = await find('html').getAttribute('lang') === 'en'
    await empty(en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await language(!en)
    await empty(!en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    assert.equal(requests,before)
  }

  async function checkSplitOriginal(market) {
    await page.goto(new URL('index.html#'+market+'/split',dist).href)
    await find('[data-state=ready] section[id="'+market+'-S"]').waitFor()
    const scenarios = originals.split.markets[market+'-S'].scenarios
    for (const mode of ['missing','late']) {
      await click('[data-case="'+mode+'"]')
      await find('[data-case="'+mode+'"][aria-pressed=true]').waitFor()
      const {strategy,hold} = scenarios[mode]
      const row = (i,key) => cells('[data-event="'+strategy.points[i].id+'"] [data-metric="'+key+'"] td')
      const en = await find('html').getAttribute('lang') === 'en'
      await splitWindow([strategy,hold],mode,en)
      assert.deepEqual(await row(0,'fees'),['0.00','0.00'])
      assert.deepEqual(await row(4,'equity'),['NA','NA'])
      assert.deepEqual(await row(5,'target'),[mode === 'late' ? '0' : '—','—'])
      for (const i of [5,6,7]) {
        const expected = [strategy,hold].map(leg => leg.points[i].equity)
        for (const value of expected) assert.equal(value === 'NA',mode === 'missing')
        assert.deepEqual(await row(i,'equity'),expected)
      }
      await layout()
    }
  }

  async function checkDayFirstLoad({market,mode,book,file}) {
    await page.goto(new URL(file+'#'+market+'/backtest',dist).href)
    const before = requests
    const raw = await text('script#backtest')
    assert.equal(JSON.parse(await text('script#plan')).backtest,createHash('sha256').update(raw).digest('hex'))
    const damaged = JSON.parse(raw)
    const column = report => report.markets[market+'-S'].scenarios[mode][book]
    const target = report => mode === 'settled' ? column(report) : column(report).points[2]
    const field = mode === 'settled' ? 'net' : 'equity'
    assert.equal(target(damaged)[field],'0.00')
    assert.notEqual(target(originals.backtest)[field],'0.00')
    target(damaged)[field] = target(originals.backtest)[field]
    assert.deepEqual(damaged,originals.backtest)
    await find('[data-state=ready],[data-state=missing]').waitFor()
    assert.equal(await find('[data-state]').getAttribute('data-state'),'missing',file)
    const en = await find('html').getAttribute('lang') === 'en'
    await empty(en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await language(!en)
    await empty(!en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await back(market,'backtest',!en)
    const peer = market === 'US' ? 'HK' : 'US'
    await open(peer,'backtest','ready')
    await ready(peer,'backtest',!en)
    await chooseDay(mode,!en)
    await ready(peer,'backtest',!en,mode)
    await back(peer,'backtest',!en)
    await open(market,'backtest','missing')
    await empty(!en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    assert.equal(requests,before)
  }

  async function checkFirstLoad({market,mode,tier,file}) {
    await page.goto(new URL(file+'#'+market+'/overnight',dist).href)
    const before = requests
    const raw = await text('script#overnight')
    assert.equal(JSON.parse(await text('script#plan')).overnight,createHash('sha256').update(raw).digest('hex'))
    // Prove that removing just the injected keys recovers the complete original.
    const report = JSON.parse(raw)
    const grid = report.markets[market+'-S'].scenarios[mode]
    const target = tier === undefined ? grid : grid[tier]
    const extras = tier !== undefined ? ['extra'] : costs ? ['strategy','hold'] : ['0','1','2']
    for (const key of extras) {
      assert.ok(Object.hasOwn(target,key))
      delete target[key]
    }
    assert.deepEqual(report,originals.overnight)
    await find('[data-state=missing],[data-state=ready]').waitFor()
    assert.equal(await find('[data-state]').getAttribute('data-state'),'missing',file)
    const en = await find('html').getAttribute('lang') === 'en'
    await empty(en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    await language(!en)
    await empty(!en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    // A mixed slot also fails when the user opens the other market.
    await back(market,'overnight',!en)
    await open(market === 'US' ? 'HK' : 'US','overnight','missing')
    await empty(!en,'missing')
    assert.doesNotMatch(await text('#app'),/\d/)
    assert.equal(requests,before)

    // Same deep link, fresh document with this profile's unmodified grid.
    await page.goto(new URL('index.html#'+market+'/overnight',dist).href)
    await find('[data-state=ready]').waitFor()
    const english = await find('html').getAttribute('lang') === 'en'
    await ready(market,'overnight',english)
    if (mode === 'gap') {
      await page.getByRole('button',{name:english ? 'Missing opening quote' : '缺开盘价',exact:true}).click()
      await ready(market,'overnight',english,'gap')
    }
  }

  async function checkComparison(caseName) {
    await page.goto(new URL('comparison-'+caseName+'.html#US/overnight',dist).href)
    await find('[data-state=ready]').waitFor()
    const before = requests
    const floating = caseName === 'float'
    const diff = caseName === 'drift' || floating
    const states = caseName === 'not-run' ? [] : [diff ? 'diff' : 'missing','match']
    if (floating) {
      const raw = await text('script#comparison')
      const original = readFileSync(new URL('index.html',dist),'utf8')
        .split('id="comparison">')[1].split('</script>')[0]
      assert.equal(JSON.parse(await text('script#plan')).comparison,createHash('sha256').update(raw).digest('hex'))
      assert.notEqual(raw,original)
      assert.equal(raw.replace('"signal":10.0,','"signal":10,'),original)
    }
    async function checkDefault(en) {
      assert.equal(await text('.replay-check strong'),(en ? 'Replay comparison' : '回放一致性')+' · 1×')
      assert.deepEqual(await find('[data-check]').evaluateAll(rows => rows.map(r => r.dataset.check)),states)
      if (caseName === 'not-run') {
        assert.equal(await text('.replay-check p'),en ? 'Not run' : '未运行')
      } else {
        assert.equal(await text('[data-book=strategy] span'),diff
          ? (en ? 'First difference' : '首个差异') : (en ? 'No complete result' : '无完整结果'))
      }
      if (diff) assert.equal(await text('[data-book=strategy] small'),floating
        ? (en ? 'Second run' : '第二次回放')+' · U2 · signal'
        : (en ? 'After restart' : '收盘后恢复')+' · U5 · cash')
      if (floating) {
        assert.doesNotMatch(await text('[data-book=strategy]'),/All 9 points match|九点全部一致/)
        assert.equal(await text('[data-book=hold] span'),en ? 'All 9 points match' : '九点全部一致')
      }
      await layout()
    }
    await checkDefault(await find('html').getAttribute('lang') === 'en')
    for (const en of [false,true,false]) {
      await language(en)
      await checkDefault(en)
      if (!costs) continue
      for (const cost of floating ? [0,2] : [2]) {
        await page.getByRole('button',{name:cost+'×',exact:true}).click()
        await ready('US','overnight',en,'full',cost)
        await page.getByRole('button',{name:'1×',exact:true}).click()
        await checkDefault(en)
      }
    }
    assert.equal(requests,before)
  }

  async function loseComparison() {
    await page.goto(new URL('index.html#HK/overnight',dist).href)
    await find('[data-state=ready]').waitFor()
    await language(true)
    await ready('HK','overnight',true)
    await find('script#comparison').evaluate(node => node.remove())
    await language(false)
    await empty(false,'missing')
    await back('HK','overnight',false)
    await open('HK','overnight','ready')
    assert.deepEqual(await cells('[data-check=missing] span'),['无完整结果','无完整结果'])
    assert.equal(await find('[data-check=match]').count(),0)
    assert.equal(await find('.points tbody tr').count(),9)
  }

  async function checkPreference(en) {
    const lang = en ? 'en' : 'zh-CN'
    assert.equal(await find('html').getAttribute('lang'),lang)
    assert.equal(await find('.languages [aria-pressed=true]').getAttribute('lang'),lang)
    assert.equal(await page.evaluate(() => localStorage.getItem('quantlab.language')),en ? 'en' : null)
  }
  await page.goto(new URL('index.html',dist).href)
  await menu(false)
  await checkPreference(false)
  const first = requests
  // A fresh context per route. The original US single-day path below also
  // checks that reloading after settlement resets the selected scenario.
  if (firstRoute) {
    const [market,kind] = firstRoute
    const id = market+'-'+kind
    const session = Object.hasOwn(sessions,kind) && sessionInspector(market,kind)
    const verify = async en => {
      assert.equal(new URL(page.url()).hash,'#'+market+'/'+kind)
      await checkPreference(en)
      if (session) await session.inspect(kind === 'split' ? 'confirmed' : 'before',en)
      else await ready(market,kind,en)
    }
    await open(market,kind,'ready')
    await verify(false)
    await capture('zh-first-'+id)
    await language(true)
    await verify(true)
    assert.equal(requests,first)
    await page.reload()
    await find('[data-state=ready]').waitFor()
    const afterReload = requests
    await verify(true)
    await capture('en-reload-'+id)
    await back(market,kind,true)
    assert.equal(requests,afterReload)
    await context.close()
    assert.deepEqual(errors,[])
    return
  }
  await open('US','backtest','ready')
  await ready('US','backtest',false)
  await checkPreference(false)
  await capture('zh-first-US-backtest')
  await chooseDay('settled',false)
  await ready('US','backtest',false,'settled')
  await language(true)
  await ready('US','backtest',true,'settled')
  assert.equal(requests,first)
  await page.reload()
  await find('[data-state=ready]').waitFor()
  const refreshed = requests
  await ready('US','backtest',true)
  await checkPreference(true)
  await capture('en-reload-US-backtest')
  await back('US','backtest',true)
  assert.equal(requests,refreshed)
  await page.reload()
  await menu(true)
  const loaded = requests
  for (const en of [false,true]) {
    await language(en)
    await menu(en)
    await capture(en ? 'en-menu' : 'zh-menu')
    for (const market of ['US','HK']) {
      for (const kind of Object.keys(sessions)) await sessionSwitches(market,kind,en)
      // Leave an unconfirmed split on one market, then check the other market's
      // original reports. No prior notice, timestamps or book cells may survive.
      const other = market === 'US' ? 'HK' : 'US'
      await open(other,'split','ready')
      await click('[data-case="missing"]')
      assert.deepEqual(await cells('[data-metric="net"] td'),['NA','NA'])
      await back(other,'split',en)
      for (const kind of Object.keys(titles)) {
        const id = (en ? 'en-' : 'zh-')+market+'-'+kind
        await open(market,kind,'ready')
        assert.equal(await find('.session,.window,.observation,[data-case]').count(),0)
        assert.doesNotMatch(await text('#app'),/SPLIT_UNCONFIRMED|SESSION_CLOSED|-split-1/)
        await ready(market,kind,en)
        await capture(id)
        if (kind === 'backtest') await daySwitches(market,en,id)
        if (kind === 'overnight') await overnightSwitches(market,en,id)
        await back(market,kind,en)
        if (kind === 'option_replay') {
          await open(other,kind,'ready')
          await ready(other,kind,en)
          await capture(id+'-to-'+other)
          await back(other,kind,en)
          await open(other,'backtest','ready')
          await ready(other,'backtest',en)
          await back(other,'backtest',en)
        }
        if (kind === 'backtest') await staleDay(market,en)
        if (kind === 'overnight' && costs) await staleScenario(market,kind,en,'remove-hold')
        if (kind !== 'option_replay') {
          await staleScenario(market,kind,en,'remove-slot')
          await staleScenario(market,kind,en,'remove-market')
        }
      }
    }
  }
  // In-memory faults only. Check the intermediate state, before switching back.
  await open('US','option_replay','ready')
  await find('script#option_replay').evaluate(node => node.remove())
  await language(false)
  await empty(false,'missing')
  await capture('zh-missing')
  await language(true)
  await empty(true,'missing')
  await capture('en-missing')
  await back('US','option_replay',true)
  await open('HK','option_replay','missing')
  await empty(true,'missing')
  await back('HK','option_replay',true)
  await find('script#backtest').evaluate(node => {node.textContent = document.getElementById('overnight').textContent})
  await open('US','backtest','missing')
  await empty(true,'missing')
  await back('US','backtest',true)
  await open('HK','overnight','ready')
  await ready('HK','overnight',true)
  await back('HK','overnight',true)
  assert.equal(requests,loaded)

  await page.goto(new URL('skipped.html',dist).href)
  await find('.picker').waitFor()
  const skipped = requests
  for (const kind of [...Object.keys(titles),...Object.keys(sessions)]) {
    await language(false)
    await open('HK',kind,'skipped')
    await empty(false,'skipped')
    await capture('zh-'+kind+'-skipped')
    await language(true)
    await empty(true,'skipped')
    await capture('en-'+kind+'-skipped')
    await back('HK',kind,true)
  }
  assert.equal(requests,skipped)
  for (const name of comparisons) await checkComparison(name)
  await loseComparison()
  for (const fixture of invalidDays) await checkDayFirstLoad(fixture)
  for (const fixture of invalidGrids) await checkFirstLoad(fixture)
  for (const fixture of invalidCloses) await checkCloseFirstLoad(fixture)
  for (const market of ['US','HK']) {
    for (const fixture of invalidEquities.filter(c => c.market === market)) await checkSplitFirstLoad(fixture)
    await checkSplitOriginal(market)
  }
  await context.close()
  assert.deepEqual(errors,[])
}

const browser = await chromium.launch({
  executablePath:process.env.CHROME_PATH,
  env:{HOME:process.env.HOME,PATH:process.env.PATH,LD_LIBRARY_PATH:process.env.CHROME_LIBS || ''},
})
let failed = false
try {
  assert.equal(browser.version(),'149.0.7827.55')
  for (const width of [1280,360,320]) {
    await suite(browser,width)
    for (const market of ['US','HK']) {
      for (const kind of [...Object.keys(titles),...Object.keys(sessions)]) {
        if (market !== 'US' || kind !== 'backtest') await suite(browser,width,[market,kind])
      }
    }
  }
} catch (error) {
  failed = true
  throw error
} finally {
  try { await browser.close() } catch (error) { if (!failed) throw error }
}
