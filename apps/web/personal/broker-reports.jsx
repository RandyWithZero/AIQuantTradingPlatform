import {useEffect,useState} from 'react'
import {Grid,Panel} from './shell.jsx'
import {reportReader,sources} from './broker-reports.mjs'

export function BrokerReports({t}) {
  const [source,select] = useState(sources[0])
  const [result,setResult] = useState({})
  const [reader] = useState(() => reportReader(setResult))
  useEffect(() => reader.cancel,[reader])
  const rows = result.reports?.[source]
  const byMarket = ([id,...cells]) => {
    const market = id.startsWith('US-') ? t('US','美国') : t('HK','香港')
    return [market+' · '+id,...cells]
  }
  const stocks = source+' · '+t('Stock fills and positions','股票成交与持仓')
  const options = source+' · '+t('Option contracts · Trading disabled','期权合约 · 交易禁用')
  return <div id="broker-reports" tabIndex={-1}>
    <Panel title={t('Synthetic broker reports · Read only','合成券商回报 · 只读')} icon="sources">
      <p className="quiet">{t(
        'Local samples only. No broker connected. Options trading disabled. Excluded from simulator balances and P&L.',
        '仅本地合成样本。未连接券商，期权交易禁用。不计入模拟账户余额和盈亏。')}</p>
      <div className="sample-controls">
        <button type="button" disabled={result.pending} onClick={reader.load}>
          {result.pending ? t('Loading samples','读取中') : t('Load samples','读取样本')}
        </button>
        <div role="group" aria-label={t('Sample source','样本来源')}>
          {sources.map(id => <button type="button" key={id} aria-pressed={source === id}
            onClick={() => select(id)}>{id}</button>)}
        </div>
      </div>
      {result.failed && <p role="alert">{t('Reports unavailable. Both samples have been cleared.',
        '回报不可用，已清除两个来源的样本。')}</p>}
      {rows && <>
        <h3>{stocks}</h3>
        <Grid label={stocks} rows={rows.stocks.map(byMarket)} headers={[t('Market'),t('Instrument'),t('Currency','币种'),
          t('Filled shares','成交股数'),t('Position (shares)','持仓股数'),t('Fee','费用')]}/>
        <h3>{options}</h3>
        <Grid label={options} rows={rows.options.map(byMarket)} headers={[t('Market'),t('Contract','合约'),t('Currency','币种'),
          t('Contracts','张数'),t('Multiplier','乘数'),t('Shares per contract','每张交割股数'),
          t('Total deliverable shares','合计交割股数')]}/>
      </>}
    </Panel>
  </div>
}
