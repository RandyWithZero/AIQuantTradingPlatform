import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {validSettlement} from './delisting.mjs'

const html = readFileSync(new URL('../dist/backtest/index.html', import.meta.url), 'utf8')
const {markets} = JSON.parse(html.split('<script id="report" type="application/json">')[1].split('</script>')[0])

for (const route of ['US-S','HK-S']) {
  for (const scenario of ['settled','unknown']) {
    test(route + ' ' + scenario + ' validates both columns before display', () => {
      const {original, [scenario]:data} = markets[route].scenarios
      const valid = row => validSettlement(row, route, scenario, original)
      assert.ok(valid(data))
      assert.equal(validSettlement(data, route, scenario, {...original,prefix:null}), false)
      const pending = scenario === 'unknown'
      const wrong = pending ? '0.00' : 'NA'
      assert.equal(data.comparison, pending ? 'NA' : '0.00')
      assert.equal(valid({...data,comparison:wrong}), false)
      assert.equal(valid({...data,comparison:'0.01'}), false)
      assert.equal(valid({...data,price:wrong}), false)
      assert.equal(valid({...data,route:route === 'US-S' ? 'HK-S' : 'US-S'}), false)
      for (const book of ['strategy','hold']) {
        const leg = data[book]
        assert.deepEqual(leg.points.slice(0,3), original.prefix[book])
        for (const i of [0,1,2]) {
          const damaged = structuredClone(data)
          damaged[book].points[i].equity = '0.00'
          assert.equal(valid(damaged), false)
        }
        const reference = structuredClone(original)
        reference.prefix[book][2].cash = '0.00'
        assert.equal(validSettlement(data, route, scenario, reference), false)
        assert.equal(valid({...data,[book]:{...leg,initial:'0.00'}}), false)
        if (!pending) {
          const lost = {...data,[book]:{...leg,net:'0.00'}}
          assert.equal(valid(lost), false)
          // Even a matching difference must not hide a false net in either column.
          const comparison = book === 'strategy' ? data.hold.net.slice(1) : data.strategy.net
          assert.equal(valid({...lost,comparison}), false)
          assert.equal(valid({...data,[book]:{...leg,credit:'0.00'}}), false)
        }
        assert.equal(valid({...data,[book]:null}), false)
        for (const key of ['credit','equity','net']) {
          assert.equal(valid({...data,[book]:{...leg,[key]:wrong}}), false)
        }
        assert.equal(valid({...data,[book]:{...leg,pending:pending ? 0 : leg.quantity}}), false)
        const copy = structuredClone(data)
        copy[book].points[3].equity = wrong
        assert.equal(valid(copy), false)
      }
    })
  }
}
