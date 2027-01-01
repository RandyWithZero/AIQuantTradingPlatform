import {useState} from 'react'
import {Panel,Grid} from './shell.jsx'
import {accountView,eventLabel,fillRows,hundredths as amount,metricRow} from './state.mjs'
import {orderLabel,reasonLabel} from './exit.mjs'

const stamp = iso => <time dateTime={iso}>{iso.replace('T',' ').replace('Z',' UTC')}</time>

function changeCell(text,tone,label) {
  return <strong className="metric-change" data-tone={tone}>
    {text}{label && <small> {label}</small>}
  </strong>
}

export function Ledger({data,t}) {
  const {accounts,orders,metrics,logs} = data
  const [selected,setSelected] = useState(null)
  // Keep only the ID across polls. Never retain rows from an earlier snapshot.
  if (selected && !orders.some(o => o.order_id === selected)) setSelected(null)
  const fills = selected ? data.fills.filter(f => f.order_id === selected) : data.fills
  function showFills(id) {
    setSelected(id)
    const heading = document.getElementById('fills-title')
    heading.focus({preventScroll:true})
    heading.scrollIntoView({block:'start'})
  }
  const strategy = t('strategy')
  const money = t('currency')
  const shares = t('shares')
  const fees = t('fees')
  const order = t('orderId')
  const route = t('instrument')
  const price = t('price')
  const side = t('side')
  const direction = row => row.side === 'SELL' ? t('sell') : t('buy')
  const orderCell = id => <>{id}<input type="button" className="show-fills" value={t('showFills')}
    aria-label={t('showFills')+' · '+order+' '+id} aria-pressed={id === selected}
    onClick={() => showFills(id)}/></>
  const tables = [
    ['performance',t('results'),'market',
      [strategy,money,t('net'),t('returns'),fees,t('winRate'),t('drawdown'),
        t('realized'),t('closed')],
      metrics.map(m => metricRow(m,t,changeCell))],
    ['orders',t('orders'),'sources',
      [order,strategy,route,money,side,shares,price,t('state'),t('reason'),'UTC'],
      orders.map(o => [orderCell(o.order_id),o.strategy,o.route,o.currency,direction(o),o.qty,amount(o.price_minor),
        orderLabel(o.status,t),o.reason ? reasonLabel(o.reason,t)+' · '+o.reason : '—',stamp(o.at)])],
    ['fills',t('fills'),'account',
      [t('executionId'),order,strategy,route,money,side,shares,price,fees,t('cashChange'),'UTC'],
      fillRows({fills},t,stamp)],
    ['events',t('log'),'info',[t('code'),t('meaning'),'UTC'],
      logs.map(l => [l.code,eventLabel(l.code,t),stamp(l.at)])],
  ]
  return <div className="stack">
    <Panel id="positions" title={t('positions')} icon="account">
      {data.valuation_invalid && <p className="position-warning" role="status">{t('valuationUnknown')}</p>}
      <div className="books">
        {accounts.map(account => {
          const us = account.currency === 'USD'
          const {id,fields,asOf,timeLabel,warning} = accountView(account,data,t)
          return <div className="book" key={id}>
            <h3>{us ? t('usStocks') : t('hkStocks')} · {id} · {account.currency}</h3>
            <dl>
              {fields.map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
            </dl>
            {warning && <p className="position-warning" role="status">{warning}</p>}
            <small>{timeLabel} {asOf ? stamp(asOf) : t('unknown')}</small>
          </div>
        })}
      </div>
    </Panel>
    {tables.map(([id,title,icon,headers,rows]) => <Panel key={id} id={id} title={title} icon={icon}>
      {id === 'events' && data.status === 'REVIEW' &&
        <p className="position-warning" role="alert">{t('logReview')}</p>}
      {id === 'fills' && selected && <div className="sample-controls">
        <p role="status">{t('fillsFor')} {selected}</p>
        <button type="button" onClick={() => showFills(null)}>{t('clearOrder')}</button>
      </div>}
      <Grid label={title} headers={headers} rows={rows}
        empty={id === 'fills' && selected ? t('noOrderFills') : t('empty')}/>
      {icon === 'market' && <p className="quiet">{t('resultsHint')}</p>}
    </Panel>)}
  </div>
}
