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
    const market = id.startsWith('US-') ? t('us') : t('hk')
    return [market+' · '+id,...cells]
  }
  const stocks = source+' · '+t('stockReports')
  const options = source+' · '+t('optionReports')
  const checks = {MATCHED:t('orderMatched')}
  const stockRow = ([id,instrument,unit,status,...values]) =>
    byMarket([id,instrument,unit,checks[status],...values])
  return <div id="broker-reports" tabIndex={-1}>
    <Panel id="broker-reports" title={t('reportsTitle')} icon="sources">
      <p className="quiet">{t('reportsHint')}</p>
      <div className="sample-controls">
        <button type="button" disabled={result.pending} onClick={reader.load}>
          {result.pending ? t('loadingSamples') : t('loadSamples')}
        </button>
        <div role="group" aria-label={t('source')}>
          {sources.map(id => <button type="button" key={id} aria-pressed={source === id}
            onClick={() => select(id)}>{id}</button>)}
        </div>
      </div>
      {result.failed && <p role="alert">{t('reportsError')}</p>}
      {rows && <>
        <h3>{stocks}</h3>
        <Grid label={stocks} rows={rows.stocks.map(stockRow)} headers={[t('market'),t('instrument'),t('currency'),
          t('orderCheck'),t('originalLimit'),t('fillPrice'),
          t('filledShares'),t('heldShares'),t('fee')]}/>
        <h3>{options}</h3>
        <Grid label={options} rows={rows.options.map(byMarket)} headers={[t('market'),t('contract'),t('currency'),
          t('contracts'),t('multiplier'),t('sharesPerContract'),
          t('delivery')]}/>
      </>}
    </Panel>
  </div>
}
