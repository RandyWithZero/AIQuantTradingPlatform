import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {languagePreference} from '../src/locale.ts'
import {reportText, languageNames} from './locale.mjs'
import {Icon} from '../src/Navigation.tsx'
import '../src/status.css'
import './style.css'

const report = JSON.parse(document.getElementById('report').textContent)
const preference = languagePreference(() => window.localStorage)
const root = createRoot(document.getElementById('app'))
const routes = [['US-S', 'US stocks', 'USD'], ['HK-S', 'HK stocks', 'HKD']]

function Fields({items, className}) {
  return <dl className={className}>
    {items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value ?? '—'}</dd></div>)}
  </dl>
}

function Ledger({result, t}) {
  return <>
    <Fields className="marks" items={[
      [t('Initial equity'), result.marks[0]],
      [t('Last bar close'), result.marks[1]],
      [t('Final quote'), result.marks[2]],
    ]}/>
    {result.fills.map(fill => <div className="fill" key={fill.quote}>
      <div className="execution">
        <b>{fill.side === 'buy' ? t('Buy') : t('Sell')}</b>
        <span>{fill.signal} → {fill.quote}</span>
        <time dateTime={fill.at}>{fill.at}</time>
      </div>
      <Fields items={[
        [t('Share change'), fill.quantity],
        [t('Fill price'), fill.price],
        [t('Fee'), fill.fee],
        [t('Cash after fill'), fill.cash],
        [t('Half-spread cost'), fill.spread],
        [t('Slippage cost'), fill.slippage],
      ]}/>
    </div>)}
  </>
}

function Market({route, name, currency, scenario, t}) {
  const market = report.markets[route]
  const data = market?.currency === currency && market.scenarios?.[scenario]
  const missing = Object.keys(report.markets).length ? t('Market data missing') : t('Not run')
  return <section id={route} aria-labelledby={route+'-title'}>
    <h2 id={route+'-title'}><Icon name="market"/>{t(name)} <small>{route}</small><span>{currency}</span></h2>
    {!data?.strategy || !data.hold ? <p className="notice">{missing}</p> : <>
      <table>
        <thead><tr><th scope="col">{t('Metric')}</th>
          <th scope="col">{t('Strategy')}</th><th scope="col">{t('Buy & hold')}</th>
        </tr></thead>
        <tbody>{[
          ['net', t('Net P&L')],
          ['fees', t('Total fees')],
          ['drawdown', t('3-point max drawdown')],
          ['shares', t('Final shares')],
        ].map(([key, title]) => <tr key={key} data-metric={key}>
          <th scope="row">{title}</th><td>{data.strategy[key] ?? '—'}</td><td>{data.hold[key] ?? '—'}</td>
        </tr>)}</tbody>
      </table>
      <h3>{t('Strategy equity and fills')}</h3>
      <div className="strategy"><Ledger result={data.strategy} t={t}/></div>
      <details>
        <summary>{t('Buy & hold details')}</summary>
        <Ledger result={data.hold} t={t}/>
      </details>
      <div className="basis">
        <p>{t('Final decision inputs')} · <b>{data.basis.join(' / ')}</b></p>
        <p>{t('Cutoff')} <time>{market.cutoff}</time></p>
        {data.available && <p>{t('Revision available')} <time>{data.available}</time></p>}
      </div>
    </>}
  </section>
}

function App({locale}) {
  const [scenario, select] = useState('original')
  const t = key => reportText(locale, key)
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
      <div className="intro"><h1>{t('Stock backtest')}</h1>
        <span>{t('LOCAL_SIM · Synthetic sample')} · UTC</span>
      </div>
      <p className="scope">{t('One synthetic stock per market. Local currencies are shown separately without FX conversion. Options not covered.')}</p>
      <div className="scenarios" role="group" aria-label={t('Bar revision timing')}>
        {[
          ['original', t('Original')],
          ['corrected', t('Before cutoff')],
          ['at-cutoff', t('At cutoff')],
          ['late', t('{delay} ms late').replace('{delay}', '1')],
        ].map(([key, title]) => <button key={key} aria-pressed={key===scenario}
          onClick={() => select(key)}>{title}</button>)}
      </div>
      <div className="markets" aria-live="polite">
        {routes.map(([route, name, currency]) => <Market key={route} {...{route, name, currency, scenario, t}}/>)}
      </div>
      <footer>
        <p>{t('Drawdown uses only initial, last bar close and final quote equity. Fills include half-spread and slippage. Fees are charged separately.')}</p>
        <p>{t('Synthetic source')} · {report.source} · {report.strategy} · SHA-256 <code>{report.digest}</code></p>
      </footer>
    </main>
  </>
}

function render(next) {
  if (next) preference.select(next)
  const {locale} = preference
  document.documentElement.lang = locale
  document.title = 'QuantLab · ' + reportText(locale, 'Stock backtest')
  root.render(<App locale={locale}/>)
}

render()
