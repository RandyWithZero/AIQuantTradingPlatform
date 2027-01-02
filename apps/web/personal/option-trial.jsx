import {useEffect,useRef,useState} from 'react'
import {Grid,Panel} from './shell.jsx'
import {hundredths} from './state.mjs'
import {readTrial} from './option-trial.mjs'

function Result({data,t}) {
  const outcomes = {
    INSUFFICIENT_DATA:t('trialInsufficient'), NOT_TRIGGERED:t('trialNoTrigger'),
    NO_ENTRY:t('trialNoEntry'), INSUFFICIENT_CASH:t('trialNoCash'),
    OPEN:t('trialOpen'), OPEN_FEE_SHORTFALL:t('trialShortfall'), CLOSED:t('trialClosed'),
  }
  const net = n => n === null ? t('unknown') : (n > 0 ? '+' : '') + hundredths(n)
  return <article>
    <h3>{data.route} · {data.currency} · {t('net')} {net(data.net_minor)}</h3>
    <dl>{[
      [t('fees'),hundredths(data.fees_minor)], [t('trialCash'),hundredths(data.cash_minor)],
      [t('trialOutstanding'),data.open_contracts], [t('premiumMultiplier'),data.multiplier],
      [t('sharesPerContract'),data.shares_per_contract],
    ].map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
    <Grid label={data.route+' · '+data.currency}
      headers={[t('trialSession'),t('trialOutcome'),t('trialEntry'),t('trialExit'),t('fees'),t('net')]}
      rows={data.segments.map(row => [row.session?.join(' ') ?? '—',outcomes[row.outcome],
        hundredths(row.entry_minor),hundredths(row.exit_minor),hundredths(row.fees_minor),net(row.net_minor)])}/>
  </article>
}

export function OptionTrial({t}) {
  const [market,setMarket] = useState('US')
  const [kind,setKind] = useState('C')
  const [result,setResult] = useState(null)
  const current = useRef(null)
  useEffect(() => () => current.current?.abort(),[])
  function reset() {
    current.current?.abort()
    current.current = null
    setResult(null)
  }
  async function run() {
    if (current.current) return
    const route = market+'-'+kind
    const request = new AbortController()
    current.current = request
    setResult('loading')
    const timer = setTimeout(() => request.abort(),5000)
    try {
      if (location.origin !== 'http://127.0.0.1:8765') throw new Error('scope')
      const response = await fetch('/api/option-trial/'+route,{
        method:'GET',mode:'same-origin',credentials:'omit',redirect:'error',cache:'no-store',signal:request.signal,
      })
      if (response.status !== 200) throw new Error('Trial unavailable')
      const body = await response.json()
      request.signal.throwIfAborted()
      if (current.current === request) setResult(readTrial(body,route))
    } catch {
      if (current.current === request) setResult('error')
    } finally {
      clearTimeout(timer)
      if (current.current === request) current.current = null
    }
  }
  return <div id="option-trial">
    <Panel id="option-trial" title={t('trialTitle')} icon="market">
      <p className="quiet">{t('trialRule')}</p>
      <div className="sample-controls">
        <label>{t('market')}<select value={market} onChange={event => {reset();setMarket(event.target.value)}}>
          <option value="US">{t('usOptions')}</option><option value="HK">{t('hkOptions')}</option>
        </select></label>
        <label>{t('contract')}<select value={kind} onChange={event => {reset();setKind(event.target.value)}}>
          <option value="C">{market}-C · {t('call')}</option><option value="P">{market}-P · {t('put')}</option>
        </select></label>
        <button type="button" disabled={result === 'loading'} onClick={run}>{t('runTrial')}</button>
      </div>
      <div aria-live="polite">
        {result === 'loading' && <p>{t('loadingSamples')}</p>}
        {result === 'error' && <p role="alert">{t('trialError')}</p>}
        {result?.route && <Result data={result} t={t}/>}
      </div>
    </Panel>
  </div>
}
