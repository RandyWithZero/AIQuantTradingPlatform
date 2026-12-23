// Sanitized in-process GET observations. The static sample never imports these.
// The harness supplies a separate synthetic permission context. HTTP status,
// no-store and the account body cannot establish read authority or freshness.
import cases from './get-ae9475c.json' with {type:'json'}

export const successes = ['Z1','Z2','Z3','P1','P2','H2']
export const denied = ['F1','F2','F3','F4','F5','F6','F7','H3']
export const failures = [...denied,'H1']

export function observation(id) {
  const {request, response} = cases[id]
  const role = {viewer:'VIEWER', auditor:'AUDITOR'}[request.session_case]
  const read = role && request.path === '/v1/SIMULATOR/accounts/A'
    ? {scope:'SIMULATOR/A', role, permission:'account:read', result:'AUTHORIZED'}
    : undefined
  return {
    path:request.path, source:'LOCAL_SIM', read,
    code:response.status, cache:response.cache_control, body:structuredClone(response.body),
  }
}
export const partial = observation('P1')
