import {useEffect,useRef,useState} from 'react'
import {Grid,Panel} from './shell.jsx'
import {hundredths} from './state.mjs'
import {loadReplay} from './option-replay.mjs'

// Event detail adapted from #39 (6814f885). Keep the original contract and
// event IDs visible even when switching language.
function Step({row,t}) {
  const names = {
    POSITION:t('openOption'),PENDING:t('pendingOption'),CANCEL:t('cancelOption'),
    EXERCISE:t('exercise'),ASSIGNMENT:t('assignment'),REVERSE:t('reversal'),
    OBSERVE:t('observation'),EXPIRY:t('expiry'),LAPSE:t('lapse'),
  }
  const relation = row.reversed_by ? t('reversedBy') :
    row.kind === 'CANCEL' ? t('cancels') : row.kind === 'REVERSE' ? t('reverses') : null
  function movement(title,before,delta,after) {
    return <div className="movement">
      <b>{title}</b>
      <dl>
        <div><dt>{t('before')}</dt><dd>{before}</dd></div>
        <div><dt>{t('change')}</dt><dd>{delta > 0 ? '+' : ''}{delta}</dd></div>
        <div><dt>{t('after')}</dt><dd>{after}</dd></div>
      </dl>
    </div>
  }
  return <li className={row.kind === 'REVERSE' ? 'reversal' : undefined}>
    <div className="event">
      <b>{row.event_id}</b> <span>{names[row.kind]}</span>
      <time dateTime={row.at}>{row.at}</time>
      {relation && <p>{relation.replace('{id}',row.reversed_by ?? row.target)}</p>}
    </div>
    <dl>
      <div><dt>{t('eventContracts')}</dt><dd>{row.qty}</dd></div>
      <div><dt>{t('remainingContracts')}</dt><dd>{row.remaining}</dd></div>
    </dl>
    {movement(t('cashCents'),row.cash_before_minor,row.cash_delta_minor,row.cash_minor)}
    {movement(t('deliveryShares'),row.shares_before,row.shares_delta,row.shares)}
  </li>
}

function Contract({item,t}) {
  const {contract_id:id,terms,stress} = item
  const market = item.market === 'US' ? t('usOptions') : t('hkOptions')
  const side = item.side === 'BUY' ? t('buy') : t('sell')
  const right = terms.right === 'CALL' ? t('call') : t('put')
  return <article aria-labelledby={'replay-'+id}>
    <h3 id={'replay-'+id}>{market} · {id} · {item.currency} · {side} · {right}</h3>
    <dl className="marks">
      <div><dt>{t('initialContracts')}</dt><dd>{item.contracts}</dd></div>
      <div><dt>{t('premiumMultiplier')}</dt><dd>{terms.multiplier}</dd></div>
      <div><dt>{t('sharesPerContract')}</dt><dd>{terms.deliverable.qty}</dd></div>
      <div><dt>{t('netDelivery')}</dt><dd>{stress.net_shares}</dd></div>
    </dl>
    <Grid label={id+' · '+t('stressTest')}
      headers={[t('vsStrike'),t('stressPrice').replace('{ccy}',item.currency),
        t('contractPnl').replace('{ccy}',item.currency)]}
      rows={stress.points.map((point,i) => [
        i === 0 ? '−10%' : '+10%',hundredths(point.spot_minor),hundredths(point.pnl_minor),
      ])}/>
    <ol>{item.events.map(row => <Step row={row} key={row.event_id} t={t}/>)}</ol>
  </article>
}

export function OptionReplay({t}) {
  const [market,select] = useState('US')
  const [result,setResult] = useState({})
  const active = useRef(null)
  useEffect(() => () => {
    active.current?.abort()
    active.current = null
  },[])
  async function load() {
    if (active.current) return
    const request = new AbortController()
    active.current = request
    setResult({pending:true})
    const timeout = setTimeout(() => request.abort(),5000)
    try {
      const contracts = await loadReplay(request.signal)
      request.signal.throwIfAborted()
      setResult({contracts})
    } catch {
      if (active.current === request) setResult({failed:true})
    } finally {
      clearTimeout(timeout)
      if (active.current === request) active.current = null
    }
  }
  return <div id="option-replay" tabIndex={-1}>
    <Panel id="option-replay" title={t('replayTitle')} icon="market">
      <p className="quiet">{t('replayHint')}</p>
      <div className="sample-controls">
        <button type="button" disabled={result.pending} onClick={load}>
          {result.pending ? t('loadingSamples') : t('loadReplay')}
        </button>
        <div role="group" aria-label={t('market')}>
          {['US','HK'].map(id => <button type="button" key={id} aria-pressed={market === id}
            onClick={() => select(id)}>{id === 'US' ? t('usOptions') : t('hkOptions')}</button>)}
        </div>
      </div>
      {result.failed && <p role="alert">{t('replayError')}</p>}
      {result.contracts?.filter(item => item.market === market).map(item =>
        <Contract item={item} key={item.contract_id} t={t}/>)}
    </Panel>
  </div>
}
