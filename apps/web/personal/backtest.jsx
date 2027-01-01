import {useEffect,useRef,useState} from 'react'
import {Panel,Grid} from './shell.jsx'
import {MAX_CONFIG_INTEGER,integerFieldError,integerInput} from './state.mjs'
import {BacktestEngineUnavailable,backtestFailure,displayRows,equityRows,markets,runBacktest,tradeRows,validInputs} from './backtest.mjs'

// Only typed fields survive loss of the snapshot, in this page's memory.
export function Backtest(props) {
  const [edits,setEdits] = useState({})
  return props.status ? <BacktestForm {...props} edits={edits} setEdits={setEdits}/> : null
}

function BacktestForm({t,source,busy,status,canPause,edits,setEdits}) {
  const running = status === 'RUNNING'
  const [base,setBase] = useState({
    'US-S':{qty:10,min_move_bps:0},'HK-S':{qty:100,min_move_bps:0},
  })
  const config = Object.fromEntries(markets.map(id => [id,{...base[id],...edits[id]}]))
  const [result,setResult] = useState(null)
  const active = useRef(null)
  useEffect(() => () => active.current?.abort(),[])

  // Keep the last confirmed label stable during a poll, but lock the action.
  const canCopy = source && !busy && !result?.pending
  function copyConfirmed() {
    if (!canCopy || active.current) return
    setResult(null)
    setEdits(current => ({...current,[source.route]:{}}))
    setBase(current => ({...current,[source.route]:source.inputs}))
  }

  function field(market,key,label,min,max,step) {
    const value = config[market][key]
    const id = 'backtest-'+market+'-'+key
    const message = integerFieldError(key,value,market,t)
    function change(event) {
      const next = integerInput(event.target.value)
      setResult(null)
      setEdits(current => ({...current,[market]:{...current[market],[key]:next}}))
    }
    return <div>
      <label htmlFor={id}>{label}</label>
      {message && <p id={id+'-error'} className="position-warning" role="status">{message}</p>}
      <input id={id} required type="number" min={min} max={max} step={step}
        aria-invalid={message ? true : undefined} aria-errormessage={message ? id+'-error' : undefined}
        value={String(value)} onChange={change}/>
    </div>
  }
  const canRun = !running && validInputs(config)
  async function submit(event) {
    event.preventDefault()
    if (!canRun || active.current) return
    const request = new AbortController()
    active.current = request
    setResult({pending:true})
    const timeout = setTimeout(() => request.abort(),5000)
    try {
      const report = await runBacktest(config,request.signal)
      request.signal.throwIfAborted()
      setResult(report)
    } catch (error) {
      setResult({failed:true,reason:error instanceof BacktestEngineUnavailable ? error.reason : null})
    } finally {
      clearTimeout(timeout)
      active.current = null
    }
  }
  const title = t('backtestTitle')
  return <div id="backtest" tabIndex={-1}>
    <Panel id="backtest" title={title} icon="market">
      <p className="quiet">{t('backtestHint')}</p>
      <p className="quiet">{t('sampleDifference')}</p>
      <div className="sample-controls">
        <button type="button" disabled={!canCopy} aria-describedby="confirmed-inputs"
          onClick={copyConfirmed}>{t('useConfirmed')}</button>
        <span id="confirmed-inputs" className="quiet">
          {source ? <>
            {source.route} · {t('shares')} {source.inputs.qty} · {t('threshold')} {source.inputs.min_move_bps}
            {source.legacy && <strong> · {t('legacyThreshold')}</strong>}
          </> : t('copyUnavailable')}
        </span>
      </div>
      <form onSubmit={submit}>
        <fieldset disabled={!!result?.pending}>
          {markets.map(id => {
            const lot = id === 'US-S' ? 1 : 100
            return <fieldset key={id}>
              <legend>{lot === 1 ? t('usStocks') : t('hkStocks')} · {id}</legend>
              {field(id,'qty',t('shares'),lot,MAX_CONFIG_INTEGER,lot)}
              {field(id,'min_move_bps',t('threshold'),0,10000,1)}
            </fieldset>
          })}
          <button type="submit" className="primary" disabled={!canRun}
            aria-describedby={running ? 'backtest-pause' : undefined}>
            {result?.pending ? t('testing') : t('runBacktest')}
          </button>
        </fieldset>
      </form>
      {result?.failed && <p role="alert">
        {backtestFailure(result.reason,status,t)}
        {result.reason === 'DEPENDENCY_UNAVAILABLE' && source && ' '+t('backtestManualReplay')}
      </p>}
      {running && <p id="backtest-pause" role="status">
        {result?.failed && result.reason !== 'RUNNING' ? t('backtestBlocked') :
          canPause ? t('backtestPause') : t('backtestPauseUnavailable')}
      </p>}
      {result?.rows && <div id="backtest-results">
        <p id="backtest-source" className="quiet">
          {t('strategy')} <strong>{result.rows[0].strategy}</strong> · {t('backtestEngine')}{' '}
          <strong>{result.engine ? result.engine.name+' '+result.engine.version : t('unknown')}</strong>
        </p>
        <Grid label={title} rows={displayRows(result.rows,t)} headers={[t('market'),t('currency'),t('backtestBuy'),
          t('backtestNet'),t('returns'),t('fees'),t('drawdown'),
          t('backtestClosed'),t('winRate')]}/>
        <p className="quiet">{t('winRateHint')}</p>
        <p className="quiet">{t('backtestDrawdownHint')}</p>
        <p className="quiet">{t('backtestTradeHint')}</p>
        {result.rows.map(m => <article key={m.route}>
          <h3>{m.route} · {t('backtestEquity')}</h3>
          <dl className="drawdown-points">
            {equityRows(m,t).map(([label,value,at]) => <div key={label}>
              <dt>{label}</dt>
              <dd>{value}</dd>
              {at && <dd><time dateTime={at}>{at}</time></dd>}
            </div>)}
          </dl>
          <Grid label={m.route+' · '+t('backtestTrades')} rows={tradeRows(m,t)}
            headers={[t('side'),t('shares'),t('backtestTradeTime'),t('fillPrice'),t('backtestTradeFee')]}
            empty={t('backtestNoTrades')}/>
        </article>)}
      </div>}
    </Panel>
  </div>
}
