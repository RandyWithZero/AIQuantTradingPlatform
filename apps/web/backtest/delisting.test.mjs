import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {validSettlement} from './delisting.mjs'

const html = readFileSync(new URL('../dist/backtest/index.html', import.meta.url), 'utf8')
const {markets} = JSON.parse(html.split('<script id="report" type="application/json">')[1].split('</script>')[0])

for (const route of ['US-S','HK-S']) {
  for (const scenario of ['settled','unknown']) {
    test(route + ' ' + scenario + ' validates both columns before display', () => {
      const data = markets[route].scenarios[scenario]
      const valid = row => validSettlement(row, route, scenario)
      assert.ok(valid(data))
      const pending = scenario === 'unknown'
      const wrong = pending ? '0.00' : 'NA'
      assert.equal(data.comparison, pending ? 'NA' : '0.00')
      assert.equal(valid({...data,comparison:wrong}), false)
      assert.equal(valid({...data,price:wrong}), false)
      assert.equal(valid({...data,route:route === 'US-S' ? 'HK-S' : 'US-S'}), false)
      for (const book of ['strategy','hold']) {
        const leg = data[book]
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
