import {useEffect,useRef,useState} from 'react'
import {Panel,Grid} from './shell.jsx'
import {markets,runBacktest,validInputs} from './backtest.mjs'

export function Backtest({t}) {
  const [config,setConfig] = useState({
    'US-S':{qty:10,min_move_bps:0},'HK-S':{qty:100,min_move_bps:0},
  })
  const [result,setResult] = useState(null)
  const active = useRef(null)
  useEffect(() => () => active.current?.abort(),[])

  function field(id,key) {
    return {value:config[id][key],onChange:event => {
      const value = event.target.value
      setResult(null)
      setConfig({...config,[id]:{...config[id],[key]:value === '' ? '' : Number(value)}})
    }}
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
  const title = t('Offline stock backtest','股票离线回测')
  return <div id="backtest" tabIndex={-1}>
    <Panel title={title} icon="market">
      <p className="quiet">{t(
        'Synthetic prices only. This backtest cannot read or change the simulator account or place orders.',
        '仅使用合成行情。回测不读写模拟账户，不发出订单。')}</p>
      <form onSubmit={submit}>
        <fieldset disabled={!!result?.pending}>
          {markets.map(id => {
            const lot = id === 'US-S' ? 1 : 100
            return <fieldset key={id}>
              <legend>{t(lot === 1 ? 'US stocks' : 'HK stocks')} · {id}</legend>
              <label>{t('Shares','股数')}
                <input required type="number" min={lot} step={lot} max={999999999} {...field(id,'qty')}/>
              </label>
              <label>{t('Threshold (bps)','涨幅阈值（基点）')}
                <input required type="number" min="0" max="10000" step="1" {...field(id,'min_move_bps')}/>
              </label>
            </fieldset>
          })}
          <button type="submit" className="primary" disabled={!validInputs(config)}>
            {result?.pending ? t('Running backtest','正在回测') : t('Run backtest','运行回测')}
          </button>
        </fieldset>
      </form>
      {result?.failed && <p role="alert">{t('Backtest unavailable. Check the inputs and service.',
        '回测结果不可用，请检查参数与服务状态。')}</p>}
      {result?.rows && <>
        <Grid label={title} rows={result.rows} headers={[t('Market'),t('Currency','币种'),
          t('Net P&L','净收益'),t('Return','收益率'),t('Fees','费用'),t('Max drawdown','最大回撤'),
          t('Closed trades','已平仓笔数'),t('Win rate','胜率')]}/>
        <p className="quiet">trend-2-v1 · {t(
          'Win rate counts profitable closed trades after fees. Blank when none have closed. A dash means unavailable.',
          '胜率只统计已平仓交易，扣费后盈利才算胜。无平仓样本时留空，横线表示估值未知。')}</p>
      </>}
    </Panel>
  </div>
}
