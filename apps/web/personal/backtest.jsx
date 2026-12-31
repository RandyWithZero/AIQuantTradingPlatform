import {useEffect,useRef,useState} from 'react'
import {Panel,Grid} from './shell.jsx'
import {integerInput,invalidIntegerText} from './state.mjs'
import {markets,runBacktest,validInputs} from './backtest.mjs'

export function Backtest({t,source,busy}) {
  const [config,setConfig] = useState({
    'US-S':{qty:10,min_move_bps:0},'HK-S':{qty:100,min_move_bps:0},
  })
  const [result,setResult] = useState(null)
  const active = useRef(null)
  useEffect(() => () => active.current?.abort(),[])

  // Keep the last confirmed label stable during a poll, but lock the action.
  const canCopy = source && !busy && !result?.pending
  function copyConfirmed() {
    if (!canCopy || active.current) return
    setResult(null)
    setConfig(current => ({...current,[source.route]:source.inputs}))
  }

  const formatError = markets.some(id => Object.values(config[id]).some(invalidIntegerText))
  function field(id,key) {
    const value = config[id][key]
    const invalid = invalidIntegerText(value)
    return {
      value:String(value),
      'aria-invalid':invalid || undefined,
      'aria-errormessage':invalid ? 'backtest-integer-error' : undefined,
      onChange:event => {
        const next = integerInput(event.target.value)
        setResult(null)
        setConfig({...config,[id]:{...config[id],[key]:next}})
      },
    }
  }
  async function submit(event) {
    event.preventDefault()
    if (!validInputs(config) || active.current) return
    const request = new AbortController()
    active.current = request
    setResult({pending:true})
    const timeout = setTimeout(() => request.abort(),5000)
    try {
      const rows = await runBacktest(config,request.signal)
      request.signal.throwIfAborted()
      setResult({rows})
    } catch {
      setResult({failed:true})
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
        {formatError && <p id="backtest-integer-error" className="position-warning" role="status">{t('integerFormat')}</p>}
        <fieldset disabled={!!result?.pending}>
          {markets.map(id => {
            const lot = id === 'US-S' ? 1 : 100
            return <fieldset key={id}>
              <legend>{lot === 1 ? t('usStocks') : t('hkStocks')} · {id}</legend>
              <label>{t('shares')}
                <input required type="number" min={lot} step={lot} max={999999999} {...field(id,'qty')}/>
              </label>
              <label>{t('threshold')}
                <input required type="number" min="0" max="10000" step="1" {...field(id,'min_move_bps')}/>
              </label>
            </fieldset>
          })}
          <button type="submit" className="primary" disabled={!validInputs(config)}>
            {result?.pending ? t('testing') : t('runBacktest')}
          </button>
        </fieldset>
      </form>
      {result?.failed && <p role="alert">{t('backtestError')}</p>}
      {result?.rows && <>
        <Grid label={title} rows={result.rows} headers={[t('market'),t('currency'),
          t('backtestNet'),t('returns'),t('fees'),t('drawdown'),
          t('backtestClosed'),t('winRate')]}/>
        <p className="quiet">trend-2-v1 · {t('winRateHint')}</p>
      </>}
    </Panel>
  </div>
}
