import {useState} from 'react'
import {casesFor,products} from './catalog.mjs'

const summary = {net:'Net P&L', fills:'Fill count'}
const holdings = {equity:'Equity',cash:'Cash',shares:'Shares',fees:'Cumulative fees',
  target:'Target shares',fill:'Fill (shares @ price)'}

function Compare({t,legs,fields}) {
  return <table>
    <thead><tr><th>{t('Metric')}</th><th>{t('Strategy')}</th><th>{t('Buy & hold')}</th></tr></thead>
    <tbody>{Object.entries(fields).map(([key,label]) =>
      <tr key={key} data-metric={key}>
        <th scope="row">{t(label)}</th>
        {legs.map((leg,i) => <td key={i}>{leg[key] ?? '—'}</td>)}
      </tr>)}</tbody>
  </table>
}

export function Session({t,report,market,canSelectScenario}) {
  const route = market+'-S'
  const stock = report.markets[route]
  const cases = casesFor(report.source,route)
  const [mode,select] = useState(Object.keys(cases)[0])
  const {strategy,hold} = stock.scenarios[mode]
  return <main className="session">
    <div className="intro">
      <h1>{t(products[report.source])}</h1>
      <span>{t('LOCAL_SIM · Synthetic sample')} · UTC</span>
    </div>
    <p className="scope">{t('Early close')} <time dateTime={stock.close}>{stock.close}</time></p>
    <p className="scope">{t('An unfilled target expires at the session boundary. Check the last quote for a new fill.')}</p>
    <div className="scenarios">
      {Object.entries(cases).map(([key,label]) => <button key={key} data-case={key}
        aria-pressed={mode === key} onClick={() => canSelectScenario() && select(key)}>{t(label)}</button>)}
    </div>
    <section id={route}>
      <h2>{route} · {t(cases[mode])}<span>{stock.currency}</span></h2>
      <Compare t={t} legs={[strategy,hold]} fields={summary}/>
      <p className="note">{t('NA means unavailable. A dash means no signal or fill.')}</p>
      {strategy.points.map((point,i) => {
        const legs = [point,hold.points[i]]
        return <div className="observation" key={point.id} data-event={point.id}>
          <h3>{point.id} · {t('Cutoff')} <time dateTime={point.at}>{point.at}</time></h3>
          <p className="basis">{t('Source time')} <time dateTime={point.source}>{point.source}</time></p>
          {point.reason && <p className="status">{t('Session closed')} · {point.reason}</p>}
          <Compare t={t} legs={legs} fields={holdings}/>
        </div>
      })}
    </section>
  </main>
}
