import type {Message} from './locale.ts'
// Local validator for the closed Ledger.account() projection. No generated API yet.
export const ledgerLabels = {
  ACCEPTED: 'Accepted',
  ACK: 'Acknowledged',
  PARTIAL: 'Partially filled',
  CANCEL_PENDING: 'Cancellation pending',
  FILLED: 'Filled',
} as const
const reasons = [
  'RECONCILE_REQUIRED', 'ALIAS_CONFLICT', 'EXECUTION_CONFLICT',
  'LIMIT_EXCEEDED', 'CORRECTION_CONFLICT', 'NEEDS_REVIEW', 'UNKNOWN_EXECUTION',
]
type Snapshot = {
  environment: 'SIMULATOR'
  account_id: 'A'
  schema_version: '1.0.0'
  cash: Record<string, string>
  available_usd: string
  reserved_usd: string
  position: {instrument_id: 'SYNTH', qty_unit: 'SHARE', qty: string}
  batch_count: number
  status: keyof typeof ledgerLabels
  hold: string | null
  fx_as_of: null
  total_value: null
}

function record(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}
function exact(row: Record<string, unknown>, fields: string[]) {
  return Object.keys(row).length === fields.length && fields.every(k => Object.hasOwn(row, k))
}
function money(value: unknown): value is string {
  return typeof value === 'string' && /^(0|[1-9][0-9]{0,17})\.[0-9]{2}$/.test(value)
}
function cents(value: string) {
  return BigInt(value.replace('.', ''))
}
// v1 books positive whole-share fills at a positive limit on one BUY order.
function consistent(qty: number, batches: number, status: string, reserved: string) {
  if (batches > qty || (batches === 0) !== (qty === 0)) return false
  if ((reserved === '0.00') !== (status === 'FILLED')) return false
  if (status === 'ACCEPTED' || status === 'ACK') return qty === 0
  return status === 'CANCEL_PENDING' || qty > 0
}
function valid(body: unknown): body is Snapshot {
  if (!record(body) || !exact(body, [
    'environment','account_id','schema_version','cash','available_usd','reserved_usd',
    'position','batch_count','status','hold','fx_as_of','total_value',
  ])) return false
  const {cash, position, status, hold, batch_count} = body
  return body.environment === 'SIMULATOR' && body.account_id === 'A'
    && body.schema_version === '1.0.0'
    && record(cash) && Object.hasOwn(cash, 'USD') && money(cash.USD)
    && Object.entries(cash).every(([code, amount]) => /^[A-Z]{3}$/.test(code) && money(amount))
    && money(body.available_usd) && money(body.reserved_usd)
    && cents(cash.USD) === cents(body.available_usd) + cents(body.reserved_usd)
    && record(position) && exact(position, ['instrument_id','qty_unit','qty'])
    && position.instrument_id === 'SYNTH' && position.qty_unit === 'SHARE'
    && typeof position.qty === 'string' && /^(0|[1-9][0-9]{0,8})$/.test(position.qty)
    && typeof batch_count === 'number' && Number.isSafeInteger(batch_count) && batch_count >= 0
    && typeof status === 'string' && Object.hasOwn(ledgerLabels, status)
    && consistent(Number(position.qty), batch_count, status, body.reserved_usd)
    && (hold === null || (typeof hold === 'string' && reasons.includes(hold)))
    && body.fx_as_of === null && body.total_value === null
}

// Read metadata belongs to the isolated test harness, never to the account JSON.
// A request number orders local reads only. It cannot establish ledger freshness.
export type Observation = {
  path: string
  source: string
  read?: { scope: string, role: string, permission: string, result: string }
  code: number
  cache: string | null
  body: unknown
}
export type Display = {label: Message, snapshot?: undefined} | {label: Message, snapshot: Snapshot}

function display(obs: Observation, origins?: WeakMap<object, Observation>): Display {
  if (!record(obs)) return {label: 'Invalid snapshot'}
  const {code, read, path, source, body} = obs
  if (code === 403 || !read || !['VIEWER', 'AUDITOR'].includes(read.role)
    || read.scope !== 'SIMULATOR/A' || read.permission !== 'account:read'
    || read.result !== 'AUTHORIZED') return {label: 'Read denied'}
  if (path !== '/v1/SIMULATOR/accounts/A' || source !== 'LOCAL_SIM')
    return {label: 'Invalid source or scope'}
  if (code === 503 && record(body) && body.detail === 'HOLD')
    return {label: 'HOLD · Read failed'}
  if (code !== 200) return {label: 'Read failed'}
  if (obs.cache !== 'no-store' || !valid(body)) return {label: 'Invalid snapshot'}
  const snapshot = structuredClone(body)
  // Associate the clone itself with its input. Never derive identity from
  // equal payload bytes, the latest verified position, or a response field.
  origins?.set(snapshot, obs)
  return {label: 'Snapshot age unknown', snapshot}
}

// The static v1 sample has no authority that could attest to a new snapshot.
// The separate test entry can exercise the same state machine with a synthetic
// verifier. Never take a verifier or proof from an Observation.
export function createReader() {
  return readCycle()
}

type CheckRead = (response: Observation) => (() => boolean) | undefined

export function readCycle(startCheck?: () => CheckRead, origins?: WeakMap<object, Observation>) {
  let pending: symbol | undefined
  let invalidated = false
  let stillValid: (() => boolean) | undefined
  let state: Display = {label: 'No snapshot'}

  function invalidate(label: Message) {
    pending = undefined
    stillValid = undefined
    invalidated = true
    state = {label}
  }

  return {
    current() {
      if (stillValid && !stillValid()) invalidate('Stale · Read no longer verified')
      return state
    },
    disconnect() {
      invalidate('Stale · Read interrupted')
    },
    revoke() {
      invalidate('Read denied')
    },
    begin() {
      const id = Symbol()
      pending = id
      stillValid = undefined
      if (!invalidated) state = {label: 'Awaiting snapshot'}
      const check = startCheck?.()
      return (obs: Observation) => {
        if (pending !== id) return
        pending = undefined
        const next = display(obs, origins)
        if (!next.snapshot) {
          invalidate(next.label)
          return
        }
        // Once a verified stream is selected, even initial and subsequent
        // reads need evidence. A bare v1 200 can never clear invalidation.
        if (startCheck || invalidated) {
          const valid = check?.(obs)
          if (!valid || !valid()) {
            invalidate('Stale · New snapshot unverified')
            return
          }
          stillValid = valid
          invalidated = false
          state = {label: 'Verified synthetic snapshot', snapshot: next.snapshot}
          return
        }
        state = next
      }
    },
  }
}

export function quoteAge(now?: number, asOf?: number) {
  if (asOf === undefined) return 'Missing'
  if (now === undefined || ![now, asOf].every(Number.isSafeInteger)) return 'Unknown'
  if (asOf > now) return 'Future timestamp'
  return now - asOf >= 5000 ? 'Expired' : 'Within window'
}

export function expiry(now?: number, expires?: number) {
  if (now === undefined || expires === undefined || ![now, expires].every(Number.isSafeInteger)) return 'Unknown'
  return now >= expires ? 'Expired' : 'Before expiry'
}
