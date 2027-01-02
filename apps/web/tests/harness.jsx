import {pageLanguage, translate, utcTime} from '../src/locale.ts'
// Test bundle only. A new page creates a new scenario, never a recovery.
import { createRoot } from 'react-dom/client'
import { flushSync } from 'react-dom'
import { accountPage, bindPage } from '../src/page.ts'
import { Status } from '../src/Status.tsx'
import { createReader, quoteAge, expiry } from '../src/status.ts'
import { recoveryFixture } from './recovery-fixture.mjs'
import { mountSyntheticPair } from './paired.mjs'

const pair = ['#paired','#paired-unproven','#paired-hidden'].includes(location.hash)
  ? mountSyntheticPair(location.hash!=='#paired-unproven',location.hash==='#paired-hidden') : undefined
const root = pair ? undefined : createRoot(document.getElementById('app'))
const fixture = ['#synthetic','#auditor'].includes(location.hash)
  ? recoveryFixture({get now() { return Date.now() }}) : undefined
// Synthetic allowance only. A browser does not promise a bounded paint.
if (fixture) fixture.session.clearBound = 100
if (fixture && location.hash === '#auditor') fixture.session.role = 'AUDITOR'
let commits = 0
let binding, pendingError
const language = !pair && pageLanguage(() => page ? page.repaint() : renderFixture())
const page = fixture && accountPage((state, beforeNavigate, origin) => {
  flushSync(() => root.render(<Status state={state} language={language} beforeNavigate={beforeNavigate}/>))
  binding = fixture.binding(state,origin)
  commits++
}, fixture.authority)
if (page) bindPage(page, window, document)
const reader = createReader()
let vector
function renderFixture() {
  const {timing, clock} = vector ?? {}
  const locale = language.preference.locale
  const t = key => translate(locale, key)
  flushSync(() => root.render(<>
    <Status state={reader.current()} clock={clock} language={language} beforeNavigate={renderFixture}/>
    {timing && <aside aria-label={t('Synthetic timing')}>
      <p>{t(quoteAge(timing.now, timing.asOf))} / {t(expiry(timing.now, timing.expires))}</p>
      <time>{utcTime(locale, timing.now)}</time>
    </aside>}
  </>))
}
if (!page && !pair) renderFixture()
let late
let callbackCalls = 0
window.observe = pair ?? (async ({event, input, timing, clock}) => {
  // Exercise the same page transitions as the sample with an isolated test verifier.
  if (page) {
    const before = commits
    if (event === 'offline' || event === 'revoke') page.clear(event)
    else if (event === 'gap') fixture.session.allowed = false
    else if (event === 'renew') {
      fixture.session.epoch++
      fixture.session.allowed = true
      fixture.session.expires = Date.now()+60000
    }
    else if (event === 'no-bound') fixture.session.clearBound = undefined
    // Split this read without replacing the earlier request-bound P1 callback.
    else if (event === 'begin-error') pendingError = page.begin()
    else if (event === 'finish-error') {
      const finish = pendingError
      pendingError = undefined
      finish(input)
    }
    else if (event === 'inspect-read') return {
      binding, starts:fixture.calls.starts, checks:fixture.calls.checks, k:fixture.watermark(),
    }
    else if (event === 'defer') {
      // Count calls at the captured completion, independent of dispatch attempts.
      const finish = new Proxy(page.begin(), {
        apply(target, receiver, args) {
          const result = Reflect.apply(target, receiver, args)
          callbackCalls++
          return result
        },
      })
      const response = fixture.attest(input, {expires:Date.now()+30000})
      late = () => finish(response)
    }
    else if (event === 'late' || event === 'deliver-pending') {
      const prior = callbackCalls
      late()
      if (event === 'deliver-pending') {
        return {
          calls:callbackCalls-prior, total:callbackCalls, commits:commits-before,
          values:!!document.querySelector('.book'),
          alert:!!document.querySelector('[role="alert"]'),
        }
      }
    }
    else {
      const now = Date.now()
      if (event === 'short-auth') {
        // A shorter authorization aborts the pending P1 epoch.
        fixture.session.expires = now+1500
        fixture.session.epoch++
      }
      const finish = page.begin()
      const expires = now + (event === 'short-snapshot' ? 1500 : 30000)
      const prove = ['attested','short-auth','short-snapshot'].includes(event)
      finish(prove ? fixture.attest(input, {expires}) : input)
      if (event === 'short-snapshot' || event === 'short-auth') return Math.min(expires,fixture.session.expires)
    }
    return commits-before
  }
  if (event === 'offline') reader.disconnect()
  else if (event === 'revoke') reader.revoke()
  else if (event === 'start') late = reader.begin()
  else if (event === 'late') late(input)
  else reader.begin()(input)
  vector = {timing, clock}
  renderFixture()
  await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))
})
