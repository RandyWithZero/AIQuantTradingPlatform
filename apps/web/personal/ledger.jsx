import {Panel,Grid} from './shell.jsx'
import {accountView,eventLabel,hundredths as amount,metricRow} from './state.mjs'
import {orderLabel,reasonLabel} from './exit.mjs'

const stamp = iso => <time dateTime={iso}>{iso.replace('T',' ').replace('Z',' UTC')}</time>

function changeCell(text,tone,label) {
  return <strong className="metric-change" data-tone={tone}>
    {text}{label && <small> {label}</small>}
  </strong>
}

export function Ledger({data,t}) {
  const {accounts,orders,fills,metrics,logs} = data
  const strategy = t('strategy')
  const money = t('currency')
  const shares = t('shares')
  const fees = t('fees')
  const order = t('orderId')
  const route = t('instrument')
  const price = t('price')
  const side = t('side')
  const direction = row => row.side === 'SELL' ? t('sell') : t('buy')
  const tables = [
    ['performance',t('results'),'market',
      [strategy,money,t('net'),t('returns'),fees,t('winRate'),t('drawdown'),
        t('realized'),t('closed')],
      metrics.map(m => metricRow(m,t,changeCell))],
    ['orders',t('orders'),'sources',
      [order,strategy,route,money,side,shares,price,t('state'),t('reason'),'UTC'],
      orders.map(o => [o.order_id,o.strategy,o.route,o.currency,direction(o),o.qty,amount(o.price_minor),
        orderLabel(o.status,t),o.reason ? reasonLabel(o.reason,t)+' · '+o.reason : '—',stamp(o.at)])],
    ['fills',t('fills'),'account',
      [t('executionId'),order,strategy,route,money,side,shares,price,fees,'UTC'],
      fills.map(f => [f.execution_id,f.order_id,f.strategy,f.route,f.currency,direction(f),f.qty,
        amount(f.price_minor),amount(f.fee_minor),stamp(f.at)])],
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
      <Grid label={title} headers={headers} rows={rows} empty={t('empty')}/>
      {icon === 'market' && <p className="quiet">{t('resultsHint')}</p>}
    </Panel>)}
  </div>
}
