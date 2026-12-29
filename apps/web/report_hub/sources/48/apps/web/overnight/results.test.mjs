import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {test} from 'node:test'
import {selectedPair} from './results.mjs'

const html = readFileSync(new URL('../dist/overnight/index.html',import.meta.url),'utf8')
const raw = html.split('<script id="report" type="application/json">')[1].split('</script>')[0]

for (const [route,currency] of [['US-S','USD'],['HK-S','HKD']]) {
  for (const scenario of ['full','gap']) {
    for (const cost of [0,1,2]) {
      test([route,scenario,cost].join(' ')+' selects only complete results', () => {
        const report = JSON.parse(raw)
        const tiers = report.markets[route].scenarios[scenario]
        const pair = tiers[cost]
        const select = () => selectedPair(report,route,currency,scenario,cost)
        assert.equal(select(),pair)
        assert.equal(pair.hold.sell,'0.00')
        for (const book of ['strategy','hold']) {
          const row = pair[book]
          if (cost === 0) assert.equal(row.fees,'0.00')
          delete pair[book]
          assert.equal(select(),null)
          pair[book] = tiers[cost === 0 ? 1 : 0][book]
          assert.equal(select(),null)
          for (const key of ['fills','buy','sell','total','turnover','spread','slippage','fees','net']) {
            pair[book] = {...row}
            delete pair[book][key]
            assert.equal(select(),null,key)
            for (const invalid of [null,false,'']) {
              pair[book][key] = invalid
              assert.equal(select(),null,key)
            }
          }
          pair[book] = row
          assert.equal(select(),pair)
        }
        delete tiers[cost]
        assert.equal(select(),null)
      })
    }
  }
}
