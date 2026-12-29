import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {languagePreference} from '../src/locale.ts'
import {reportText, languageNames} from './locale.mjs'
import {Icon} from '../src/Navigation.tsx'
import {isDelisting, validSettlement} from './delisting.mjs'
import '../src/status.css'
import './style.css'

function readReport() {
  const nodes = document.querySelectorAll('script#report[type="application/json"]')
  if (nodes.length !== 1) return null
  try {
    const data = JSON.parse(nodes[0].textContent)
    return data?.source === 'micro-129-v1' && data.markets && typeof data.markets === 'object' &&
      !Array.isArray(data.markets) ? data : null
  } catch {
    return null
  }
}

const initial = readReport()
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

function Settlement({scenario,data,t}) {
  const pending = scenario === 'unknown'
  const legs = [data.strategy,data.hold]
  return <div className="settlement" data-case={scenario}>
    <div className={pending ? 'outcome pending' : 'outcome'}>
      <b>{pending ? t('Holdings pending verification') : t('Settlement credited once')}</b>
      <span>{t('Per share')} <b>{data.price}</b></span>
    </div>
    <table>
      <thead><tr><th scope="col">{t('Metric')}</th>
        <th scope="col">{t('Strategy')}</th><th scope="col">{t('Buy & hold')}</th>
      </tr></thead>
      <tbody>{[
        ['equity',t('Final equity')], ['net',t('Net P&L')], ['credit',t('Distribution')],
        ['cash',t('Final cash')], ['shares',t('Final shares')], ['pending',t('Pending shares')],
        ['fees',t('Total fees')], ['drawdown',t('3-point max drawdown')],
        ['initial',t('Initial equity')], ['quantity',t('Shares bought')], ['buyPrice',t('Fill price')],
      ].map(([key,label]) => <tr key={key} data-metric={key}>
        <th scope="row">{label}</th>{legs.map(leg => <td key={leg.book}>{leg[key]}</td>)}
      </tr>)}</tbody>
    </table>
    <p className="comparison">{t('Net P&L difference vs hold')} <b>{data.comparison}</b></p>
    <h3>{t('Equity through delisting')}</h3>
    <table className="timeline">
      <thead><tr><th scope="col">{t('Event')} · UTC</th>
        <th scope="col">{t('Strategy')}</th><th scope="col">{t('Buy & hold')}</th>
      </tr></thead>
      <tbody>{data.strategy.points.map((p,i) => <tr key={p.id} data-event={p.id}>
        <th scope="row">{p.id} <time dateTime={p.at}>{p.at}</time></th>
        {legs.map(leg => <td key={leg.book}>{leg.points[i].equity}</td>)}
      </tr>)}</tbody>
    </table>
  </div>
}

function Market({report, route, name, currency, scenario, t}) {
  const market = report?.markets[route]
  const current = market?.currency === currency &&
    JSON.stringify(market) === JSON.stringify(initial?.markets[route])
  const selected = current && market.scenarios?.[scenario]
  const data = isDelisting(scenario) && !validSettlement(selected,route,scenario,market?.scenarios?.original)
    ? null : selected
  const missing = report && !Object.keys(initial.markets).length && !Object.keys(report.markets).length
    ? t('Not run') : t('Market data missing')
  return <section id={route} aria-labelledby={route+'-title'}>
    <h2 id={route+'-title'}><Icon name="market"/>{t(name)} <small>{route}</small><span>{currency}</span></h2>
    {!data?.strategy || !data.hold ? <p className="notice">{missing}</p>
      : isDelisting(scenario) ? <Settlement {...{scenario,data,t}}/> : <>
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
  // Read once per render for both markets, including language and scenario changes.
  const live = readReport()
  const report = initial && live?.digest === initial.digest && live?.strategy === initial.strategy ? live : null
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
      <div className="delist-options" role="group" aria-label={t('Delisting')}>
        <b>{t('Delisting')}</b>
        <button aria-pressed={scenario === 'settled'} onClick={() => select('settled')}>{t('Settlement confirmed')}</button>
        <button aria-pressed={scenario === 'unknown'} onClick={() => select('unknown')}>{t('Settlement unknown')}</button>
      </div>
      <div className="markets" aria-live="polite">
        {routes.map(([route, name, currency]) => <Market key={route} {...{report, route, name, currency, scenario, t}}/>)}
      </div>
      <footer>
        <p>{isDelisting(scenario)
          ? t('Delisting ends the replay. A distribution is not a sale. Unverified equity and comparisons are unavailable.')
          : t('Drawdown uses only initial, last bar close and final quote equity. Fills include half-spread and slippage. Fees are charged separately.')}</p>
        {report && <p>{isDelisting(scenario) ? t('Base sample') : t('Synthetic source')} · {report.source} · {report.strategy} · SHA-256 <code>{report.digest}</code></p>}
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
