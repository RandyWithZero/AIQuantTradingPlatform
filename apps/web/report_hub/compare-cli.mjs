import {readFileSync} from 'node:fs'
import {books,compare,parseComparison,routes} from './compare.mjs'

const data = parseComparison(readFileSync(0,'utf8'))
console.log(JSON.stringify({plan:data.plan}))
for (const route of routes) {
  for (const mode of ['full','gap']) {
    for (const book of books) {
      const key = [route,mode === 'gap' ? 'missing-open' : mode,book].join('/')
      const result = compare(data,route,mode,book)
      console.log(JSON.stringify({key,result,rows:data.groups[key]}))
      if (result.state !== 'match') process.exitCode = 1
    }
  }
}
