import {createRoot} from 'react-dom/client'
import {languagePreference} from '../src/locale.ts'
import {Icon} from '../src/Navigation.tsx'
import {languageNames} from '../backtest/locale.mjs'
import {events, optionText} from './locale.mjs'
import {readContracts} from './history.mjs'
import '../src/status.css'
import '../backtest/style.css'
import './style.css'

const root = createRoot(document.getElementById('app'))
const language = languagePreference(() => window.localStorage)

function Movement({title, before, delta, after, t}) {
  return <div className="movement">
    <b>{title}</b>
    <dl>
      <div><dt>{t('Before')}</dt><dd>{before}</dd></div>
      <div><dt>{t('Change')}</dt><dd>{delta > 0 ? '+' : ''}{delta}</dd></div>
      <div><dt>{t('After')}</dt><dd>{after}</dd></div>
    </dl>
  </div>
}

function Step({row, t}) {
  const relation = row.reversed_by ? t('Reversed by {id}') :
    row.kind === 'CANCEL' ? t('Cancels {id}') : row.kind === 'REVERSE' ? t('Reverses {id}') : null
  return <li className={row.kind === 'REVERSE' ? 'reversal' : undefined}>
    <div className="event">
      <b>{row.event_id}</b> <span>{t(events[row.kind])}</span>
      <time dateTime={row.at}>{row.at}</time>
      {relation && <p>{relation.replace('{id}', row.reversed_by ?? row.target)}</p>}
    </div>
    <dl className="quantities">
      <div><dt>{t('Contracts')}</dt><dd>{row.qty}</dd></div>
      <div><dt>{t('Remaining')}</dt><dd>{row.remaining}</dd></div>
    </dl>
    <Movement title={t('Cash (cents)')} before={row.cash_before_minor}
      delta={row.cash_delta_minor} after={row.cash_minor} t={t}/>
    <Movement title={t('Delivery (shares)')} before={row.shares_before}
      delta={row.shares_delta} after={row.shares} t={t}/>
  </li>
}

function Contract({item, t}) {
  const {contract_id:id, terms} = item
  return <section id={id} aria-labelledby={id+'-heading'}>
    <h2 id={id+'-heading'} tabIndex={-1}>
      <Icon name="market"/>{t(item.market === 'US' ? 'US options' : 'HK options')}
      <code>{id}</code><small>{t(item.side === 'BUY' ? 'Buy' : 'Sell')} · {t(terms.right === 'CALL' ? 'Call' : 'Put')}</small>
      <span>{item.currency}</span>
    </h2>
    <dl className="marks">
      <div><dt>{t('Initial contracts')}</dt><dd>{item.contracts}</dd></div>
      <div><dt>{t('Premium multiplier')}</dt><dd>{terms.multiplier}</dd></div>
      <div><dt>{t('Shares per contract')}</dt><dd>{terms.deliverable.qty}</dd></div>
    </dl>
    <ol aria-label={t('Event')}>{item.events.map(row => <Step row={row} t={t} key={row.event_id}/>)}</ol>
  </section>
}

function App({contracts, locale}) {
  const t = key => optionText(locale, key)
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
      {language.unavailable && <small role="status">{t('Language preference cannot be saved')}</small>}
    </div></header>
    <main>
      <div className="intro"><h1>{t('Option event replay')}</h1><span>{t('LOCAL_SIM · Synthetic sample')} · UTC</span></div>
      <p className="scope">{t('Synthetic events only. Options trading is disabled. This is neither a strategy backtest nor trading acceptance.')}</p>
      {contracts ? <>
        <div className="jump" role="navigation" aria-label={t('Jump to contract')}>
          {contracts.map(item => <a href={'#'+item.contract_id+'-heading'} key={item.contract_id}>
            {item.contract_id} · {item.currency}
          </a>)}
        </div>
        <p className="note">{t('Cash in local cents. Each contract starts separately.')}</p>
        {contracts.map(item => <Contract item={item} t={t} key={item.contract_id}/>)}
      </> : <p className="error" role="alert">{t('Incomplete or invalid replay. All results hidden.')}</p>}
    </main>
  </>
}

function render(next) {
  if (next) language.select(next)
  const {locale} = language
  const contracts = readContracts(document.getElementById('replay')?.textContent)
  document.documentElement.lang = locale
  document.title = 'QuantLab · ' + optionText(locale, 'Option event replay')
  root.render(<App contracts={contracts} locale={locale}/>)
}

render()
