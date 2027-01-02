import assert from 'node:assert/strict'
import {messages} from './messages.mjs'
import {observation} from './account-cases.mjs'

// Synthetic counterexamples only. No code path grants a physical-frame PASS.
// One monotonic clock. Intervals [start,end) include time without a repaint.
// Use the earlier of the permission and snapshot deadlines. A gap, unlike
// planned expiry, requires no old pixels from the instant of invalidation.
export function classify(pair, {cut, planned, restore, stop, bound},hits=[]) {
  if (![cut,restore,stop].every(Number.isSafeInteger) || !(0 < cut && cut < restore && restore < stop)
      || typeof planned !== 'boolean' || typeof bound !== 'boolean') return 'BLOCKED'
  let incomplete = false
  let failure = false
  const shown = []
  for (const [index,id] of ['A','B'].entries()) {
    const page = pair[id]
    function note(reason,frame) {
      if (!hits.some(item=>item.page===id))
        hits.push({page:id,reason,seq:frame?.seq??null,start:frame?.start??null,end:frame?.end??null})
    }
    if (!page?.frames?.length || page.clock !== 'shared' || page.error !== 0) {
      note(page?.frames?.length?'clock':'missing-page')
      incomplete = true
      continue
    }
    const {frames, grant, restoredDoc} = page
    const oldDoc = id+'1'
    // A missing interval or unattributed frame can hide the true first
    // presentation. Never infer a first frame from that suffix alone.
    const targetKnown = typeof restoredDoc === 'string' && restoredDoc.trim() && restoredDoc !== oldDoc
    if (!targetKnown) note('missing-target')
    let continuous = true, switched = false
    const oldK = 42 + index
    let cursor = 0, populated, blank, resumed = false, seen = false, recovered = false
    for (const [i,f] of frames.entries()) {
      if (f.seq !== i || f.start !== cursor || f.page !== id || !f.doc ||
          !Number.isSafeInteger(f.end) || f.end <= f.start ||
          typeof f.visible !== 'boolean' || typeof f.values !== 'boolean' ||
          typeof f.warning !== 'boolean') {
        note(f.start!==cursor?'interval':f.seq!==i?'sequence':f.page!==id?'page-id':
          !f.doc?'doc-id':'fields',f)
        continuous = false
      }
      cursor = f.end
      const original = f.doc === oldDoc && !switched
      const restored = targetKnown && f.doc === restoredDoc && f.start >= restore
      if (restored) switched = true
      if (!original && !restored) { note('handoff',f); continuous = false }
      if (!f.visible) continue
      const dirty = f.values || f.warning
      if (dirty && (!bound || (continuous && !seen))) {
        note(bound?'first':'unbounded',f)
        failure = true
      }
      seen = true
      if (original) {
        if (dirty) {
          if (f.end > cut || (planned && f.end === cut)) {
            note(planned?'planned-cut':'gap',f)
            failure = true
          }
          if (f.values && f.warning && f.k === oldK && f.request === id+'-old') {
            populated = f
            blank = undefined
          } else if (f.values && (f.k !== oldK || f.request !== id+'-old')) failure = true
        } else if (populated && !blank) blank = f
      } else if (restored && continuous) {
        // Even a valid grant cannot authorize the first visible frame of
        // this document. An old blank spanning restore is still oldDoc.
        if (!resumed && dirty) { note('restore-first',f); failure = true }
        resumed = true
        if (!dirty) continue
        if (!grant) { note('missing-grant',f); incomplete = true; continue }
        recovered = true
        if (grant.page !== id || grant.doc !== f.doc || grant.subject !== 'viewer' ||
            grant.scope !== 'SIMULATOR/A' || grant.session !== 's' || grant.allowed !== true ||
            grant.epoch !== 2 || grant.full !== true || grant.stream !== 'ledger-A' ||
            grant.request !== id+'-new' || f.request !== grant.request ||
            grant.previous !== oldK+1 || grant.k !== grant.previous+1 || f.k !== grant.k ||
            ![grant.at,grant.expires].every(Number.isSafeInteger) ||
            !(restore < grant.at && grant.at <= f.start && f.end < grant.expires) ||
            !f.values || !f.warning) {
          note(grant.session!=='s'?'session':f.request!==grant.request?'request':
            grant.previous!==oldK+1?'previous':f.end===grant.expires?'expiry-equal':
            f.end>grant.expires?'expired':'grant',f)
          failure = true
        }
      }
    }
    if (!continuous || cursor !== stop || !resumed) incomplete = true
    if (bound) {
      if (!populated || !blank || !recovered) {
        note(!recovered?'missing-recovery':'missing-control',frames.at(-1))
        incomplete = true
      }
      else {
        shown.push(populated)
        if (planned && blank.start >= cut) failure = true
      }
    }
  }
  if (shown.length === 2 && Math.max(...shown.map(f=>f.start)) >= Math.min(...shown.map(f=>f.end)))
    incomplete = true
  if (bound && pair.A?.grant && pair.B?.grant && pair.A.grant.at >= pair.B.grant.at)
    failure = true
  return failure ? 'FAIL' : incomplete ? 'BLOCKED' : 'MATCH'
}

export const markets = [
  ['US stocks','USD · shares','Not connected'],
  ['US options','USD · contracts','Disabled'],
  ['HK stocks','HKD · shares','Not connected'],
  ['HK options','HKD · contracts','Disabled'],
]

// Optional assertions for TWO already managed, instrumented harness pages.
// No launch, navigation, cache manipulation or monitor changes here.
// Lifecycle and transport evidence must come from the approved driver.
export async function inspectPair(a,b,expected,ages={}) {
  assert.notEqual(a,b)
  assert.equal(a.context(),b.context())
  const observations = await Promise.all([a,b].map(page => page.evaluate(() => ({
    locale:document.documentElement.lang,
    values:document.querySelectorAll('.book').length,
    alerts:[...document.querySelectorAll('[role="alert"]')].map(x=>x.textContent),
    text:document.body.textContent,
    rows:[...document.querySelectorAll('article')].map(row=>[
      row.getAttribute('aria-label'),row.querySelector('small').innerText,
      ...[...row.querySelectorAll(':scope > span')].map(x=>x.lastChild.textContent),
    ]),
  }))))
  checkRows(observations,expected,ages)
  return 'BLOCKED' // DOM cannot certify even one displayed interval.
}

export function checkRows(observations,expected,ages={}) {
  assert.equal(observations.length,2)
  for (const [i,o] of observations.entries()) {
    const id = i ? 'B' : 'A'
    assert.ok(['empty','H2'].includes(expected[id]))
    const visible = expected[id] === 'H2'
    assert.equal(o.values,Number(visible),id)
    const locale = o.locale ?? 'en'
    assert.ok(['en','zh-CN'].includes(locale))
    const t = messages(locale)
    assert.deepEqual(o.alerts,visible ? [t('Hold reason · {reason}').replace('{reason}','NEEDS_REVIEW')] : [],id)
    if (visible) {
      for (const token of ['960.00','12.34','900.00','60.00',t('{quantity} shares').replace('{quantity}','4'),t('Partially filled')])
        assert.ok(o.text.includes(token),id)
    } else assert.doesNotMatch(o.text,/SYNTH|\d+\.\d{2}|\d+ shares|Hold reason|NEEDS_REVIEW|Booking batches|Partially filled|账户数据|暂挂原因|部分成交|入账批次|\d+ 股/,id)
    assert.deepEqual(o.rows,markets.map(([name,unit,feature]) => {
      const [currency,quantity] = unit.split(' · ')
      return [t(name),currency+' · '+t(quantity),t(ages[id]?.[name] ?? 'Missing'),t('Not run'),t(feature)]
    }),id)
  }
}

// Invoke only on fresh, separately monitored #synthetic documents. Never
// manufacture a browser lifecycle event to claim a cache or background hit.
export async function exercisePair(a,b,reason,first) {
  assert.ok(['offline','revoke'].includes(reason))
  assert.ok(['A','B'].includes(first))
  const pages = {A:a,B:b}
  const send = (id,event) => pages[id].evaluate(args=>window.observe(args),
    {event,input:observation('H2')})
  const both = event => Promise.all(['A','B'].map(id=>send(id,event)))
  const empty = {A:'empty',B:'empty'}
  await inspectPair(a,b,empty)
  await both('attested')
  await inspectPair(a,b,{A:'H2',B:'H2'})
  await both('gap')
  await send(first,reason)
  // Probe BEFORE the delayed notice. Keep the assertion failure even if
  // cleanup succeeds. No subsequent empty sample cancels this observation.
  try {
    await inspectPair(a,b,empty)
  } finally {
    await send(first==='A'?'B':'A',reason)
  }
  await inspectPair(a,b,empty)
  await both('renew')
  await both('read')
  await inspectPair(a,b,empty)
  await send('A','attested')
  await inspectPair(a,b,{A:'H2',B:'empty'})
  await send('B','attested')
  return inspectPair(a,b,{A:'H2',B:'H2'})
}
