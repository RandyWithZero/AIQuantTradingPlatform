import {createRoot} from 'react-dom/client'
import {languagePreference} from '../src/locale.ts'
import {Icon} from '../src/Navigation.tsx'
import {App as Day, Bar} from '../backtest/view.jsx'
import {App as Night, selectCost} from '../overnight/view.jsx'
import {App as Options} from '../option_replay/view.jsx'
import {reportText} from '../backtest/locale.mjs'
import {markets, products, openReport} from './catalog.mjs'
import {Session} from './session.jsx'
import {Comparison} from './comparison.jsx'
import zh from './messages.json'
import '../src/status.css'
import '../backtest/style.css'
import '../overnight/style.css'
import '../option_replay/style.css'
import './style.css'

const root = createRoot(document.getElementById('app'))
const preference = languagePreference(() => window.localStorage)
const views = {backtest:Day,overnight:Night,option_replay:Options,half_day:Session,split:Session}
const descriptions = {
  backtest:'Revisions, fills and delisting',
  overnight:selectCost ? 'Three cost levels, equity and drawdown' : 'Nine observations and drawdown',
  option_replay:'Call and put event histories',
  half_day:'Early close and later fills',
  split:'Shares and cash across the split',
}
const marketNames = {US:'US market',HK:'Hong Kong market'}
const status = {loading:'Checking report',missing:'Report missing or invalid',skipped:'Not run'}
let market = 'US'
let product = 'backtest'
let result = null
let navigation = 0

function Menu({t}) {
  return <main className="picker">
    <div className="intro"><h1>{t('Offline reports')}</h1><span>{t('LOCAL_SIM · Synthetic sample')} · UTC</span></div>
    <p className="scope">{t('Select a market and report type. Only synthetic data is shown.')}</p>
    <fieldset><legend>{t('Market')}</legend>
      <div className="choices">{Object.entries(markets).map(([id,currency]) =>
        <button key={id} aria-pressed={market === id} data-market={id}
          onClick={() => {market = id; render()}}>
          {t(marketNames[id])} <b>{currency}</b>
        </button>)}</div>
    </fieldset>
    <fieldset><legend>{t('Report type')}</legend>
      <div className="choices">{Object.keys(products).map(id =>
        <button key={id} data-product={id} aria-pressed={product === id}
          onClick={() => {product = id; render()}}>
          <Icon name={id === 'option_replay' ? 'sources' : 'market'}/>
          {t(products[id])}<small>{t(descriptions[id])}</small>
        </button>)}</div>
    </fieldset>
    <button className="view" autoFocus={navigation > 1}
      onClick={() => {location.hash = market+'/'+product}}>{t('View report')} →</button>
  </main>
}

function Viewer({t,locale,market,product,result}) {
  const View = views[product]
  return <div data-state={result.state} className={product} onClick={jump}>
    <div className="return">
      <button autoFocus onClick={() => {location.hash = 'home'}}>← {t('Back to reports')}</button>
      <span>{t(marketNames[market])} · {markets[market]} · {t(products[product])}</span>
    </div>
    {result.state === 'ready'
      ? <View locale={locale} market={market} report={result.report} contracts={result.contracts} t={t}
          comparison={(mode,cost) => <Comparison data={result.comparison} t={t} mode={mode} cost={cost}
            route={market+'-S'} grid={result.report.markets[market+'-S'].scenarios[mode]} tiered={!!selectCost}/>}
          canSelectScenario={() => canSelectScenario(result)}/>
      : <main><h1>{t(products[product])}</h1><p className="notice" role="status">{t(status[result.state])}</p></main>}
  </div>
}

// Keep the original option heading links within the selected route.
function jump(event) {
  const link = event.target.closest('.jump a')
  if (!link) return
  event.preventDefault()
  const heading = document.getElementById(link.hash.slice(1))
  heading?.focus({preventScroll:true})
  heading?.scrollIntoView()
}

function revalidateReport() {
  if (result?.state === 'ready' && !result.current()) result = {state:'missing'}
}

// A stock scenario normally updates only the child. Reject stale clicks before
// select() and replace the entire detail view on this same interaction.
function canSelectScenario(snapshot) {
  if (snapshot !== result) return false
  revalidateReport()
  if (result.state === 'ready') return true
  render()
  return false
}

function render(next) {
  if (next) preference.select(next)
  revalidateReport()
  const {locale} = preference
  const t = key => Object.hasOwn(zh,key) ? locale === 'en' ? key : zh[key] : reportText(locale,key)
  document.documentElement.lang = locale
  document.title = 'QuantLab · '+t(result ? products[product] : 'Offline reports')
  root.render(<>
    <Bar locale={locale} preference={preference} render={render}/>
    {result ? <Viewer key={navigation} {...{locale,t,market,product,result}}/> : <Menu t={t}/>}
  </>)
}

async function navigate() {
  const ticket = ++navigation
  const [region,kind,...rest] = location.hash.slice(1).split('/')
  window.scrollTo(0,0)
  if (rest.length || !Object.hasOwn(markets,region) || !Object.hasOwn(products,kind)) {
    result = null
    render()
    return
  }
  market = region
  product = kind
  result = {state:'loading'}
  render()
  const loaded = await openReport(region,kind)
  if (ticket !== navigation || location.hash !== '#'+region+'/'+kind) return
  result = loaded
  render()
}

window.addEventListener('hashchange',navigate)
navigate()
