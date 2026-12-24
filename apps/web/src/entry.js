import {pageLanguage} from './locale.ts'
import {accountPair, bindPage} from './page.ts'

// Both renderers share one preference. Rebuild only the controllers, keeping
// the same per-root verifiers (including their independent stream anchors).
export function mountReadOnly(renderer, authorities, proof, host) {
  const roots = {A:document.getElementById('app'), B:document.getElementById('app-peer')}
  const names = Object.keys(roots).filter(name=>roots[name])
  const verifiers = {...authorities}
  const pages = {}
  const language = pageLanguage(()=>names.forEach(name=>pages[name].repaint()))
  const sinks = {}
  for (const name of names) sinks[name] = renderer(roots[name],language)
  let active, prior
  function attach(next, owner) {
    if (active) {
      if (!active.closed.aborted || !prior || !owner || owner.lifetime === prior.lifetime) return false
      try {
        for (const name of names) {
          const offered = next?.[name], old = prior[name]
          const local = verifiers[name]?.localCoverage?.()
          if (!offered || offered.epoch <= old.epoch || offered.signal === old.signal ||
              !local || local.epoch !== offered.epoch || local.signal !== offered.signal) return false
        }
      } catch {
        return false
      }
    }
    const pair = accountPair(roots,next,owner)
    if (active && !pair.issue) return false
    active = pair
    prior = pair.issue && {A:{...next.A},B:{...next.B},lifetime:owner.lifetime}
    for (const name of names) {
      pages[name] = pair[name]((...args)=>{
        if (active === pair) sinks[name](...args)
      },verifiers[name])
    }
    return !!pair.issue && names.every(name=>pair.issue[name])
  }
  attach(proof,host)
  // A lifecycle event must always reach the current generation exactly once.
  for (const name of names) bindPage({clear:reason=>pages[name].clear(reason)},window,document)
  return {language,pages,rebuild:attach,get issue(){return active.issue}}
}
