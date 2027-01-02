import assert from 'node:assert/strict'
import {createHash} from 'node:crypto'
import test from 'node:test'
import {bindingReader,matchesBinding,validBinding} from './broker-binding.mjs'

const base = {synthetic:true,connected:false,trading_enabled:false,live_enabled:false,
  allow_options:false,saved:false,sources:['IBKR','TIGER'],state:'UNBOUND'}
const first = 'a'.repeat(32), second = 'b'.repeat(32)
for (const [source,label] of [['IBKR','•••• 0102'],['TIGER','•••• 0202']]) {
  const option_id = source+'-DEMO-2'
  const choice = {option_id,label}
  const choosing = {...base,source,state:'CHOOSING',choices:[choice],flow_id:first}
  const confirming = {...base,source,state:'CONFIRMING',...choice,flow_id:second}
  const saved = {...base,source,state:'SIMULATED',...choice,saved:true,binding_id:first}
  test(source+' verifies the selected option, rotated flow and exact receipts',() => {
    const select = {action:'select',source,flow_id:first,option_id}
    const confirm = {action:'confirm',source,flow_id:second,option_id}
    assert.ok(matchesBinding(choosing,{action:'authorize',source}))
    assert.ok(matchesBinding(confirming,select))
    assert.ok(matchesBinding(saved,confirm))
    assert.ok(matchesBinding(base,{action:'cancel',source,flow_id:first}))
    assert.ok(matchesBinding(base,{action:'unlink',source,binding_id:first}))
    assert.ok(!matchesBinding({...confirming,flow_id:first},select))
    assert.ok(!matchesBinding(saved,{...confirm,option_id:source+'-DEMO-1'}))
    assert.ok(!matchesBinding(saved,{...confirm,source:source==='IBKR'?'TIGER':'IBKR'}))
    assert.ok(!matchesBinding(saved,select))
    assert.ok(!matchesBinding(saved,{action:'unlink',source,binding_id:first}))
  })
  test(source+' rejects unsafe, incomplete or unmasked views',() => {
    for (const patch of [{connected:true},{allow_options:true},{live_enabled:true},{trading_enabled:true},
      {synthetic:false},{sources:[source,source]},{saved:false},{saved:1},{binding_id:null},{flow_id:first},
      {label:'unmasked'},{label:'•••• 0101'},{option_id:'other'},{extra:'ignored'}])
      assert.ok(!validBinding({...saved,...patch}))
    for (const choices of [[],[choice,choice],[{...choice,option_id:'other'}],[{...choice,label:'unmasked'}]])
      assert.ok(!validBinding({...choosing,choices}))
    assert.ok(!validBinding({...base,saved:true}))
    assert.ok(!validBinding({...confirming,flow_id:''}))
  })
}

test('a late read cannot restore the old view or unlock a newer request',async () => {
  const results = [], pending = []
  const reader = bindingReader(value => results.push(value),(_,signal) =>
    new Promise(resolve => pending.push({signal,resolve})))
  const firstRead = reader.read()
  await reader.read()
  assert.equal(pending.length,1)
  reader.cancel()
  const secondRead = reader.read()
  assert.equal(pending[0].signal.aborted,true)
  pending[0].resolve({view:'stale'})
  await firstRead
  await reader.read()
  assert.equal(pending.length,2)
  pending[1].resolve({view:base})
  await secondRead
  assert.deepEqual(results,[{pending:true},{pending:true},{view:base}])
})

test('binding receipts cover both byte streams, verb, path and fresh request ID',async t => {
  const original = Object.getOwnPropertyDescriptor(globalThis,'location')
  globalThis.location = {origin:'http://127.0.0.1:8765'}
  t.after(() => {
    if (original) Object.defineProperty(globalThis,'location',original)
    else delete globalThis.location
  })
  let fault
  const ids = new Set(), results = []
  const command = {action:'cancel',source:'IBKR',flow_id:first}
  const stub = t.mock.method(globalThis,'fetch',async (path,options) => {
    const {method,headers,body} = options
    const id = headers['X-Binding-Request']
    assert.match(id,/^[a-f0-9]{32}$/)
    assert.ok(!ids.has(id))
    ids.add(id)
    assert.equal(path,'/api/broker-binding')
    const raw = Buffer.from(body ?? [])
    const response = Buffer.from(JSON.stringify(base,null,2)+' ')
    const proof = createHash('sha256').update(['binding-v1',fault === 'nonce' ? 'old' : id,
      fault === 'method' ? 'PUT' : method,fault === 'path' ? '/' : path,''].join('\0'))
      .update(raw).update(fault === 'request' ? ' \0' : '\0')
      .update(response).update(fault === 'response' ? ' ' : '').digest('hex')
    const reply = new Response(response)
    if (fault !== 'missing') reply.headers.set('X-Binding-Proof',proof)
    if (fault === 'duplicate') reply.headers.append('X-Binding-Proof',proof)
    return reply
  })
  const reader = bindingReader(value => results.push(value))
  for (const action of [undefined,command]) {
    for (fault of [null,'missing','duplicate','nonce','method','path','request','response',null]) {
      await reader.read(action)
      const call = stub.mock.calls.at(-1)
      assert.equal(call.error,undefined)
      const options = call.arguments[1]
      assert.equal(options.method,action ? 'POST' : 'GET')
      assert.equal(Buffer.from(options.body ?? []).toString(),action ? JSON.stringify(command) : '')
      assert.deepEqual(results.splice(0),[{pending:true},fault ? {error:'unknown'} : {view:base}])
    }
  }
  assert.equal(ids.size,18)
  assert.equal(stub.mock.callCount(),18)
})
