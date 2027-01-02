import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import test from 'node:test'
import {compare,parseComparison} from './compare.mjs'

// Exercise the actual staged output, including the original report beside it.
const html = readFileSync(new URL('../dist/index.html',import.meta.url),'utf8')
const slot = id => html.split('type="application/json" id="'+id+'">')[1].split('</script>')[0]
const data = parseComparison(slot('comparison'))
const night = JSON.parse(slot('overnight'))
const runs = ['first','second','resumed']

test('numeric token errors respect point order, including an invalid baseline', () => {
  const key = 'US-S/full/strategy'
  const copy = structuredClone(data)
  const group = copy.groups[key]
  const check = () => compare(parseComparison(JSON.stringify(copy)),'US-S','full','strategy')
  group.resumed[4].fees++
  group.second[1].signal = JSON.rawJSON('10.0')
  assert.deepEqual(check(),{state:'diff',point:'U2',path:'second',field:'signal'})
  group.resumed[0].cash++
  assert.deepEqual(check(),{state:'diff',point:'U1',path:'resumed',field:'cash'})
  group.resumed[0].cash--
  for (const path of runs) group[path][1].signal = JSON.rawJSON('10.0')
  assert.deepEqual(check(),{state:'diff',point:'U2',path:'first',field:'signal'})
})

for (const route of ['US-S','HK-S']) {
  for (const mode of ['full','gap']) {
    for (const book of ['strategy','hold']) {
      const key = [route,mode === 'gap' ? 'missing-open' : mode,book].join('/')
      const grid = night.markets[route].scenarios[mode]
      const displayed = (process.env.HUB_PROFILE === 'costs' ? grid[1] : grid)[book]
      const check = (input,cost=1) => compare(input,route,mode,book,cost,displayed)
      test(key+' compares nine actual rows including the fifth slot', () => {
        assert.ok(displayed)
        assert.deepEqual(check(data),{state:'match'})
        for (const path of runs) {
          const rows = data.groups[key][path]
          assert.equal(rows.length,9)
          assert.deepEqual(rows,data.groups[key].first)
          assert.deepEqual(rows.filter(p => p.trade?.shares > 0).map(p => p.event),[route[0]+'3'])
          assert.deepEqual(rows.map(p => p.fees),[0,0,100,100,100,100,100,
            book === 'strategy' ? 200 : 100,book === 'strategy' ? 200 : 100])
          if (mode === 'gap') {
            const p = rows[4]
            assert.deepEqual([p.reason,p.equity,p.source_hash,p.signal,p.trade],['MISSING',null,null,null,null])
            assert.equal(displayed.points[4].equity,'NA')
          }
        }
        for (const cost of [0,2]) assert.deepEqual(check(data,cost),{state:'other'})
        const mismatch = structuredClone(displayed)
        mismatch.points[4].equity = '0.00'
        assert.deepEqual(compare(data,route,mode,book,1,mismatch),
          {state:'diff',point:route[0]+'5',path:'report',field:'equity'})
      })
      test(key+' earliest point wins, including a restored ledger drift', () => {
        const copy = structuredClone(data)
        const group = copy.groups[key]
        group.resumed[4].cash++
        group.second[6].signal = 42
        assert.deepEqual(check(copy),{state:'diff',point:route[0]+'5',path:'resumed',field:'cash'})
        group.resumed[4].cash--
        assert.deepEqual(check(copy),{state:'diff',point:route[0]+'7',path:'second',field:'signal'})
        group.resumed[2].trade.fee++
        assert.deepEqual(check(copy),{state:'diff',point:route[0]+'3',path:'resumed',field:'trade.fee'})
        group.second[1].source_hash = null
        assert.equal(check(copy).field,'source_hash')
      })
      test(key+' missing runs, short tapes and wrong inputs cannot match', () => {
        assert.equal(check(null).state,'missing')
        for (const path of runs) {
          const copy = structuredClone(data)
          copy.groups[key][path].pop()
          assert.equal(check(copy).state,'missing')
          delete copy.groups[key][path]
          assert.equal(check(copy).state,'missing')
        }
        const copy = structuredClone(data)
        copy.groups[key].input = ''
        assert.equal(check(copy).state,'missing')
      })
      test(key+' reject common duplicate purchases, double fees and zero-filled gaps', () => {
        for (const field of ['trade','fees',...(mode === 'gap' ? ['equity'] : [])]) {
          const copy = structuredClone(data)
          for (const path of runs) {
            const rows = copy.groups[key][path]
            rows[4][field] = field === 'trade' ? rows[2].trade : field === 'fees' ? 200 : 0
          }
          assert.deepEqual(check(copy),{state:'diff',point:route[0]+'5',path:'first',field})
        }
      })
    }
  }
}
