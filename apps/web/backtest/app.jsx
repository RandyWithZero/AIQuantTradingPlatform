import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {languagePreference, translate} from '../src/locale.ts'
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

function Ledger({result, label}) {
  return <>
    <Fields className="marks" items={[
      [label('初始权益', 'Initial equity'), result.marks[0]],
      [label('末根收盘', 'Last bar close'), result.marks[1]],
      [label('末次报价', 'Final quote'), result.marks[2]],
    ]}/>
    {result.fills.map(fill => <div className="fill" key={fill.quote}>
      <div className="execution">
        <b>{fill.side === 'buy' ? label('买入', 'Buy') : label('卖出', 'Sell')}</b>
        <span>{fill.signal} → {fill.quote}</span>
        <time dateTime={fill.at}>{fill.at}</time>
      </div>
      <Fields items={[
        [label('股数变动', 'Share change'), fill.quantity],
        [label('成交价', 'Fill price'), fill.price],
        [label('手续费', 'Fee'), fill.fee],
        [label('成交后现金', 'Cash after fill'), fill.cash],
        [label('半价差成本', 'Half-spread cost'), fill.spread],
        [label('滑点成本', 'Slippage cost'), fill.slippage],
      ]}/>
    </div>)}
  </>
}

function Market({route, name, currency, scenario, label, t}) {
  const market = report.markets[route]
  const data = market?.currency === currency && market.scenarios?.[scenario]
  const missing = Object.keys(report.markets).length ? label('本市场缺数据', 'Market data missing') : t('Not run')
  return <section id={route} aria-labelledby={route+'-title'}>
    <h2 id={route+'-title'}><Icon name="market"/>{t(name)} <small>{route}</small><span>{currency}</span></h2>
    {!data?.strategy || !data.hold ? <p className="notice">{missing}</p> : <>
      <table>
        <thead><tr><th scope="col">{label('指标', 'Metric')}</th>
          <th scope="col">{label('策略', 'Strategy')}</th><th scope="col">{label('买入持有', 'Buy & hold')}</th>
        </tr></thead>
        <tbody>{[
          ['net', label('净收益', 'Net P&L')],
          ['fees', label('总手续费', 'Total fees')],
          ['drawdown', label('三点最大回撤', '3-point max drawdown')],
          ['shares', label('期末股数', 'Final shares')],
        ].map(([key, title]) => <tr key={key} data-metric={key}>
          <th scope="row">{title}</th><td>{data.strategy[key] ?? '—'}</td><td>{data.hold[key] ?? '—'}</td>
        </tr>)}</tbody>
      </table>
      <h3>{label('策略权益与逐笔成交', 'Strategy equity and fills')}</h3>
      <div className="strategy"><Ledger result={data.strategy} label={label}/></div>
      <details>
        <summary>{label('买入持有基准明细', 'Buy & hold details')}</summary>
        <Ledger result={data.hold} label={label}/>
      </details>
      <div className="basis">
        <p>{label('末次决策依据', 'Final decision inputs')} · <b>{data.basis.join(' / ')}</b></p>
        <p>{label('决策截止', 'Cutoff')} <time>{market.cutoff}</time></p>
        {data.available && <p>{label('修订可用', 'Revision available')} <time>{data.available}</time></p>}
      </div>
    </>}
  </section>
}

function App({locale}) {
  const [scenario, select] = useState('original')
  const t = key => translate(locale, key)
  const label = (zh, en) => locale === 'en' ? en : zh
  return <>
    <header><div className="bar">
      <strong><svg width="32" height="26" viewBox="0 0 32 26" aria-hidden="true">
        <path d="M1 22 12 4h7L8 22zm11 0 7-11 4 6-3 5zm12 0 3-5 4 5z" fill="currentColor"/>
      </svg>QuantLab</strong>
      <b>SIMULATOR / A</b><span>{t('Read only')}</span>
      <div className="languages" role="group" aria-label={t('Language')}>
        <button lang="zh-CN" aria-pressed={locale==='zh-CN'} onClick={() => render('zh-CN')}>简体中文</button>
        <i aria-hidden="true">/</i>
        <button lang="en" aria-pressed={locale==='en'} onClick={() => render('en')}>English</button>
      </div>
      {preference.unavailable && <small role="status">{t('Language preference cannot be saved')}</small>}
    </div></header>
    <main>
      <div className="intro"><h1>{label('股票回测', 'Stock backtest')}</h1>
        <span>{t('LOCAL_SIM · Synthetic sample')} · UTC</span>
      </div>
      <p className="scope">{label('每个市场一只合成股票。金额按本币列示，不折算、不合并。期权未覆盖。',
        'One synthetic stock per market. Local currencies are shown separately without FX conversion. Options not covered.')}</p>
      <div className="scenarios" role="group" aria-label={label('行情修订时点', 'Bar revision timing')}>
        {[
          ['original', label('原始行情', 'Original')],
          ['corrected', label('提前修订', 'Before cutoff')],
          ['at-cutoff', label('截止时修订', 'At cutoff')],
          ['late', label('晚 1 毫秒', '1 ms late')],
        ].map(([key, title]) => <button key={key} aria-pressed={key===scenario}
          onClick={() => select(key)}>{title}</button>)}
      </div>
      <div className="markets" aria-live="polite">
        {routes.map(([route, name, currency]) => <Market key={route} {...{route, name, currency, scenario, t, label}}/>)}
      </div>
      <footer>
        <p>{label('三点回撤仅按初始、末根收盘、末次报价的权益计算。成交价已含半价差和滑点，手续费另扣。',
          'Drawdown uses only initial, last bar close and final quote equity. Fills include half-spread and slippage. Fees are charged separately.')}</p>
        <p>{label('合成来源', 'Synthetic source')} · {report.source} · {report.strategy} · SHA-256 <code>{report.digest}</code></p>
      </footer>
    </main>
  </>
}

function render(next) {
  if (next) preference.select(next)
  const {locale} = preference
  document.documentElement.lang = locale
  document.title = locale === 'en' ? 'QuantLab · Stock backtest' : 'QuantLab · 股票回测'
  root.render(<App locale={locale}/>)
}

render()
