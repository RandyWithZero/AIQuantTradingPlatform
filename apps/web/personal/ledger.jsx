import {Panel,Grid} from './shell.jsx'
import {accountView,hundredths as amount,metricRow} from './state.mjs'
import {orderLabel,reasonLabel} from './exit.mjs'

const stamp = iso => <time dateTime={iso}>{iso.replace('T',' ').replace('Z',' UTC')}</time>

export function Ledger({data,t}) {
  const {accounts,orders,fills,metrics,logs} = data
  const strategy = t('Strategy','策略')
  const money = t('Currency','币种')
  const shares = t('Shares','股数')
  const fees = t('Fees','费用')
  const order = t('Order ID','订单号')
  const route = t('Instrument')
  const price = t('Price','价格')
  const side = t('Side','方向')
  const direction = row => row.side === 'SELL' ? t('Sell','卖出') : t('Buy','买入')
  const tables = [
    [t('Strategy results','策略表现'),'market',
      [strategy,money,t('Net P&L','净盈亏'),t('Return','收益率'),fees,t('Win rate','胜率'),t('Max drawdown','最大回撤'),
        t('Realized P&L','已实现盈亏'),t('Closed trades','完整平仓次数')],
      metrics.map(m => metricRow(m,t))],
    [t('Orders and risk checks','订单与风控'),'sources',
      [order,strategy,route,money,side,shares,price,t('State','状态'),t('Reason','原因'),'UTC'],
      orders.map(o => [o.order_id,o.strategy,o.route,o.currency,direction(o),o.qty,amount(o.price_minor),
        orderLabel(o.status,t),o.reason ? reasonLabel(o.reason,t)+' · '+o.reason : '—',stamp(o.at)])],
    [t('Booked fills','已入账成交'),'account',
      [t('Execution ID','成交号'),order,strategy,route,money,side,shares,price,fees,'UTC'],
      fills.map(f => [f.execution_id,f.order_id,f.strategy,f.route,f.currency,direction(f),f.qty,
        amount(f.price_minor),amount(f.fee_minor),stamp(f.at)])],
    [t('Event log','事件日志'),'info',[t('Code','事件代码'),'UTC'],logs.map(l => [l.code,stamp(l.at)])],
  ]
  return <div className="stack">
    <Panel title={t('Cash, positions and quotes','资金、持仓与行情')} icon="account">
      {data.valuation_invalid && <p className="position-warning" role="status">{t(
        'Current valuation unknown. Historical quotes are shown below.',
        '当前估值未知，下方仅显示历史报价。')}</p>}
      <div className="books">
        {accounts.map(account => {
          const us = account.currency === 'USD'
          const {id,fields,asOf,timeLabel,warning} = accountView(account,data,t)
          return <div className="book" key={id}>
            <h3>{t(us ? 'US stocks' : 'HK stocks')} · {id} · {account.currency}</h3>
            <dl>
              {fields.map(([label,value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
            </dl>
            {warning && <p className="position-warning" role="status">{warning}</p>}
            <small>{timeLabel} {asOf ? stamp(asOf) : t('Unknown','未知')}</small>
          </div>
        })}
      </div>
    </Panel>
    {tables.map(([title,icon,headers,rows]) => <Panel key={icon} title={title} icon={icon}>
      <Grid label={title} headers={headers} rows={rows} empty={t('No records','暂无记录')}/>
      {icon === 'market' && <p className="quiet">{t(
        'Local currencies only. Unknown means unpriced. Win rate counts full closes only. A dash means no sample.',
        '按原币分列。未知表示缺少有效估值。胜率只计完整平仓，横线表示无样本。')}</p>}
    </Panel>)}
  </div>
}
