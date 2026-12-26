import {mountStatus} from '../src/mount.jsx'
import {observation} from './account-cases.mjs'
import {recoveryFixture} from './recovery-fixture.mjs'

// Isolated harness only. The host owns both roots for this scenario. No
// request, authority, grant or response can be supplied by the caller.
export function mountSyntheticPair(proven,initiallyHidden=false) {
  // A synthetic visibility input before bindPage, not a background tab.
  if (initiallyHidden) {
    if (document.visibilityState!=='visible' || Object.hasOwn(document,'visibilityState'))
      throw Error('Expected an unmodified visible document')
    Object.defineProperty(document,'visibilityState',{configurable:true,value:'hidden'})
  }
  const a = document.getElementById('app')
  const b = document.createElement('div')
  b.id = 'app-peer'
  a.after(b)
  const clock = {get now(){return Date.now()}}
  const f = {A:recoveryFixture(clock),B:recoveryFixture(clock)}
  for (const source of Object.values(f)) source.session.clearBound = 100
  const proof = () => ({A:f.A.authority.localCoverage(),B:f.B.authority.localCoverage(),
    localOnly:()=>undefined})
  function host() {
    const connection = new AbortController(), removal = new AbortController()
    return {connection,removal,lifetime:connection.signal,
      beforeDetach:(left,right)=>left===a && right===b ? removal.signal : undefined}
  }
  let owner = proven ? host() : undefined
  const commits = {A:0,B:0}, binding = {}
  const entry = mountStatus({A:f.A.authority,B:f.B.authority},proof(),owner,(n,state,origin)=>{
    commits[n]++
    binding[n] = f[n].binding(state,origin)
    if (initiallyHidden && commits[n]===1) {
      const root = n==='A'?a:b
      const blank = document.documentElement.lang==='en'?'No snapshot':'暂无快照'
      if (state.label!=='No snapshot' || binding[n]!==null ||
          root.querySelector('[role=status]')?.textContent!==blank ||
          root.querySelector('.book,[role=alert],.cash,.position') ||
          /SYNTH|NEEDS_REVIEW|\d+\.\d{2}/.test(root.textContent))
        throw Error('Populated first commit '+n)
    }
  })
  function report(n) {
    const {starts,checks,deletes} = f[n].calls
    return {commits:commits[n],binding:binding[n],k:f[n].watermark(),starts,checks,deletes}
  }
  return ({event,name})=>{
    let accepted
    if (event==='read') {
      const deliver = entry.pages[name].begin()
      accepted = !!deliver
      if (deliver) deliver(f[name].attest(observation('H2'),{expires:clock.now+30000}))
    } else if (event==='offline' || event==='revoke') {
      // One explicit notice. Do not notify or abort the peer here.
      entry.pages[name].clear(event)
    } else if (event==='close') owner?.connection.abort()
    else if (event==='rebuild') {
      if (!owner) throw Error('No synthetic host')
      for (const source of Object.values(f)) source.session.epoch++
      owner = host()
      if (!entry.rebuild(proof(),owner)) throw Error('Pair rebuild refused')
    } else if (event!=='inspect') throw Error('Unknown pair event')
    return {accepted,paired:!!entry.issue,A:report('A'),B:report('B')}
  }
}
