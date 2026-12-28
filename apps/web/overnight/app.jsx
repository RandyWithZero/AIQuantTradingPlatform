import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {languagePreference} from '../src/locale.ts'
import {languageNames} from '../backtest/locale.mjs'
import {overnightText} from './locale.mjs'
import {selectedPair} from './results.mjs'
import {Icon} from '../src/Navigation.tsx'
import '../src/status.css'
import '../backtest/style.css'
import './style.css'

const preference = languagePreference(() => window.localStorage)
const root = createRoot(document.getElementById('app'))
const routes = [['US-S', 'US stocks', 'USD'], ['HK-S', 'HK stocks', 'HKD']]

function readReport() {
  const slots = document.querySelectorAll('script#report')
  if (slots.length !== 1 || slots[0].type !== 'application/json') return null
  try {
    const data = JSON.parse(slots[0].textContent)
    return data?.source === 'overnight-v1' && data.strategy === 'trend-2-v1' ? data : null
  } catch {
    return null
  }
}

function Utc({value}) {
  if (value === 'NA') return 'NA'
  return <time dateTime={value}>{value.slice(0,10)}<br/>{value.slice(11,-1)}</time>
}

function Columns({t, label}) {
  return <thead><tr>
    <th scope="col">{label}</th>
    <th scope="col">{t('Strategy')}</th>
    <th scope="col">{t('Buy & hold')}</th>
  </tr></thead>
}

function Market({report, route, name, currency, scenario, cost, t}) {
  const pair = selectedPair(report,route,currency,scenario,cost)
  const legs = ['strategy', 'hold']
  return <section id={route} aria-labelledby={route+'-title'}>
    <h2 id={route+'-title'}><Icon name="market"/>{t(name)} <small>{route}</small><span>{currency}</span></h2>
    {!pair ? <p className="notice" role="status">{t('Market data missing')}</p> : <>
      <table className="summary">
        <caption>{t('Cost multiplier')} · {cost}×</caption>
        <Columns t={t} label={t('Metric')}/>
        <tbody>{[
          ['net', t('Net P&L')],
          ['fills', t('Fills')],
          ['buy', t('Buy value')],
          ['sell', t('Sell value')],
          ['total', t('Gross traded value')],
          ['turnover', t('Two-sided turnover')],
          ['spread', t('Half-spread cost')],
          ['slippage', t('Slippage cost')],
          ['fees', t('Total fees')],
          ['shares', t('Final shares')],
          ['drawdown', t('Max drawdown')],
          ['peak', t('Peak')],
          ['trough', t('Trough')],
        ].map(([key,title]) => <tr key={key} data-metric={key}>
          <th scope="row">{title}</th>
          {legs.map(leg => <td key={leg}>
            {key === 'peak' || key === 'trough' ? <Utc value={pair[leg][key]}/> : pair[leg][key]}
          </td>)}
        </tr>)}</tbody>
      </table>
      <table className="points">
        <caption>{t('Equity and cumulative fees')}</caption>
        <Columns t={t} label="UTC"/>
        <tbody>{pair.strategy.points.map((point,i) =>
          <tr key={point.id} data-event={point.id} className={point.equity === 'NA' ? 'gap' : undefined}>
            <th scope="row"><Utc value={point.at}/></th>
            {legs.map(leg => {
              const observation = pair[leg].points[i]
              return <td key={leg}>
                <b>{observation.equity}</b>
                <small>{t('Cumulative fees')} <span>{observation.fees}</span></small>
              </td>
            })}
          </tr>
        )}</tbody>
      </table>
    </>}
  </section>
}

function App({locale}) {
  const [{scenario,cost}, select] = useState({scenario:'full',cost:1})
  // Read once per interaction for both markets, including language changes.
  const report = readReport()
  const t = key => overnightText(locale, key)
  return <>
    <header><div className="bar">
      <strong><svg width="32" height="26" viewBox="0 0 32 26" aria-hidden="true">
        <path d="M1 22 12 4h7L8 22zm11 0 7-11 4 6-3 5zm12 0 3-5 4 5z" fill="currentColor"/>
      </svg>QuantLab</strong>
      <b>SIMULATOR / A</b><span>{t('Read only')}</span>
      <div className="languages" role="group" aria-label={t('Language')}>
        <button lang="zh-CN" aria-pressed={locale==='zh-CN'} onClick={() => render('zh-CN')}>{languageNames['zh-CN']}</button>
        <i aria-hidden="true">/</i>
        <button lang="en" aria-pressed={locale==='en'} onClick={() => render('en')}>{languageNames.en}</button>
      </div>
      {preference.unavailable && <small role="status">{t('Language preference cannot be saved')}</small>}
    </div></header>
    <main>
      <div className="intro"><h1>{t('Overnight stock backtest')}</h1>
        <span>{t('LOCAL_SIM · Synthetic sample')} · UTC</span>
      </div>
      <p className="scope">{t('One synthetic stock per market. Local currencies are shown separately without FX conversion. Options not covered.')}</p>
      <div className="scenarios" role="group" aria-label={t('Opening quote on day two')}>
        {[['full',t('Complete quotes')],['gap',t('Missing opening quote')]].map(([key,title]) =>
          <button key={key} aria-pressed={scenario === key} onClick={() => select({scenario:key,cost})}>{title}</button>)}
      </div>
      <div className="costs" role="group" aria-labelledby="cost-label">
        <b id="cost-label">{t('Cost multiplier')}</b>
        {[0,1,2].map(level => <button key={level} aria-pressed={cost === level}
          onClick={() => select({scenario,cost:level})}>{level}×</button>)}
      </div>
      <p className="cost-note">{t('Scales half-spread, slippage and fees together. Gross traded value excludes fees. Turnover compares buys plus sells with starting equity.')}</p>
      <p className="explanation" role="status">{scenario === 'gap'
        ? t('Opening equity, drawdown and both extrema are unavailable. Later quotes still support net P&L.')
        : t('Nine observations across two sessions. Fees are already included in equity.')}</p>
      <div className="markets">
        {routes.map(([route, name, currency]) => <Market key={route} {...{report, route, name, currency, scenario, cost, t}}/>)}
      </div>
      {report && <footer>{t('Synthetic source')} · {report.source} · {report.strategy} · UTC</footer>}
    </main>
  </>
}

function render(next) {
  if (next) preference.select(next)
  const {locale} = preference
  document.documentElement.lang = locale
  document.title = 'QuantLab · ' + overnightText(locale, 'Overnight stock backtest')
  root.render(<App locale={locale}/>)
}

render()
