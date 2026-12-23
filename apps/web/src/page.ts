import {readCycle, type Display, type Observation} from './status.ts'

// No authority is wired into the offline page. Only the isolated tests supply
// a verifier. A blank first render is mandatory even when a prior K is known.
export function accountPage(commit: (state: Display) => void,
                            verify?: Parameters<typeof readCycle>[0]) {
  const reader = readCycle(verify ?? (() => () => undefined))
  let active = true
  let pending: symbol | undefined
  const paint = () => commit(reader.current())
  function clear(reason: 'offline' | 'revoke' | 'suspend' | 'restore') {
    if (reason === 'suspend') active = false
    if (reason === 'restore') active = true
    pending = undefined
    if (reason === 'revoke') reader.revoke()
    else reader.disconnect()
    paint()
  }
  paint()

  return {
    clear,
    begin() {
      if (!active || !verify) return
      const token = pending = Symbol()
      const accept = reader.begin()
      paint()
      return (response: Observation) => {
        if (pending !== token) return
        pending = undefined
        accept(response)
        paint()
      }
    },
  }
}

// Lifecycle events can withdraw a display, never authorize a read. A callback
// cannot prove the last visible pixel was removed by an upstream deadline.
export function bindPage(page: ReturnType<typeof accountPage>, win: Window, doc: Document) {
  const suspend = () => page.clear('suspend')
  const restore = () => page.clear(doc.visibilityState === 'visible' ? 'restore' : 'suspend')
  win.addEventListener('offline', () => page.clear('offline'))
  win.addEventListener('pagehide', suspend)
  win.addEventListener('pageshow', event => { if (event.persisted) restore() })
  doc.addEventListener('visibilitychange', restore)
  doc.addEventListener('freeze', suspend)
  doc.addEventListener('resume', restore)
  if (doc.visibilityState !== 'visible') suspend()
}
