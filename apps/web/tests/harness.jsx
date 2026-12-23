// Test bundle only. A new page creates a new scenario, never a recovery.
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { accountPage } from '../src/page.ts'
import { Status } from '../src/Status.tsx'
import { createReader, quoteAge, expiry } from '../src/status.ts'
import { recoveryFixture } from './recovery-fixture.mjs'

const root = createRoot(document.getElementById('app'))
const fixture = ['#synthetic','#auditor'].includes(location.hash) ? recoveryFixture() : undefined
if (fixture && location.hash === '#auditor') fixture.session.role = 'AUDITOR'
const page = fixture && accountPage(state => {
  flushSync(() => root.render(<Status state={state}/>))
}, fixture.startCheck)
const reader = createReader()
let late
window.observe = async ({event, input, timing, clock}) => {
  // Exercise the same page transitions as the sample with an isolated test verifier.
  if (page) {
    if (event === 'offline' || event === 'revoke') page.clear(event)
    else if (event === 'start') late = page.begin()
    else if (event === 'late') late(input)
    else {
      fixture.clock.now++
      const finish = page.begin()
      finish(event === 'attested' ? fixture.attest(input) : input)
    }
    return
  }
  if (event === 'offline') reader.disconnect()
  else if (event === 'revoke') reader.revoke()
  else if (event === 'start') late = reader.begin()
  else if (event === 'late') late(input)
  else reader.begin()(input)
  root.render(<>
    <Status state={reader.current()} clock={clock}/>
    {timing && <aside aria-label="Synthetic timing">
      {quoteAge(timing.now, timing.asOf)} / {expiry(timing.now, timing.expires)}
    </aside>}
  </>)
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
}
