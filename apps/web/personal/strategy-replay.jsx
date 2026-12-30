import {useLayoutEffect,useRef,useState} from 'react'
import {Panel} from './shell.jsx'
import {currency,hundredths,modelLabel} from './state.mjs'
import {orderLabel,reasonLabel} from './exit.mjs'
import {loadReplay} from './strategy-replay.mjs'

function Fields({name,rows}) {
  return <dl className={name}>{rows.map(([label,value]) =>
    <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

function Valuation({data,t}) {
  const {first_frame:frame,outcome,reason,end_reason} = data
  const money = n => hundredths(n)+' '+frame.currency
  const time = at => <time dateTime={at}>{at.replace('T',' ').replace('Z','')}</time>
  const rows = [
    [t('modelDecision'),(frame.action === 'BUY' ? t('buySignal') : t('holdSignal'))+' · '+frame.action],
    [t('executionResult'),outcome === 'HOLD' ? t('noOpeningOrder') : orderLabel(outcome,t)+' · '+outcome],
  ]
  if (reason) rows.push([t('reason'),reasonLabel(reason,t)+' · '+reason])
  rows.push(
    [t('referencePrice'),money(frame.reference_minor)],
    [t('openingPrice'),money(frame.price_minor)],
    [t('openingAt'),time(frame.at)],
    [t('replayEnd'),(end_reason === 'STOP_LOSS' ? t('replayStop') : t('replayLast'))+' · '+end_reason],
    [t('replayAt'),time(data.end_at)],
    [t('replayPrice'),money(data.end_price_minor)],
    [t('remaining'),data.shares],
    [t('fees'),money(data.fees_minor)],
    [t('replayNet'),money(data.net_minor)],
  )
  return <Fields name="valuation" rows={rows}/>
}

export function StrategyReplay({config,busy,t}) {
  const [result,setResult] = useState(null)
  const active = useRef(null)
  // Workspace is keyed by the full saved configuration. Losing trust or
  // changing even one limit retires this instance, including A → B → A.
  useLayoutEffect(() => () => {
    active.current?.abort()
    active.current = null
  },[])
  async function run() {
    if (busy || active.current) return
    const request = new AbortController()
    active.current = request
    setResult({pending:true})
    const timeout = setTimeout(() => request.abort(),5000)
    try {
      const data = await loadReplay(config,request.signal)
      request.signal.throwIfAborted()
      if (active.current === request) setResult({data})
    } catch {
      if (active.current === request) setResult({failed:true})
    } finally {
      clearTimeout(timeout)
      if (active.current === request) active.current = null
    }
  }
  const legacy = !Object.hasOwn(config,'min_move_bps')
  return <div id="strategy-replay">
    <Panel title={t('strategyReplay')} icon="market">
      <p className="quiet">{t('strategyHint')}</p>
      <Fields name="settings" rows={[
        [t('replaySettings'),config.strategy+' · '+modelLabel(config.model,t)+' · '+config.model],
        [t('market'),config.route+' · '+currency[config.route]],
        [t('orderSize'),config.qty],
        [t('threshold'),legacy ? 0 : config.min_move_bps],
        [t('positionLimit'),config.max_shares],
        [t('orderCap'),config.max_order_minor],
        [t('stopLoss'),config.stop_loss_bps],
      ]}/>
      {legacy && <p className="quiet">{t('legacyThreshold')}</p>}
      <button type="button" disabled={busy || !!result?.pending} onClick={run}>
        {result?.pending ? t('replayPending') : t('runReplay')}
      </button>
      <div aria-live="polite">
        {result?.failed && <p role="alert">{t('replayFailed')}</p>}
        {result?.data && <Valuation data={result.data} t={t}/>}
      </div>
    </Panel>
  </div>
}
