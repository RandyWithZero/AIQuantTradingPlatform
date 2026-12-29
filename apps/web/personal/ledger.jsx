import {Panel,Grid} from './shell.jsx'
import {hundredths as amount} from './state.mjs'

const percent = value => value === null ? '—' : amount(value)+'%'
const stamp = iso => <time dateTime={iso}>{iso.replace('T',' ').replace('Z',' UTC')}</time>

export function Ledger({data,t}) {
  const {accounts,quotes,orders,fills,metrics,logs} = data
  const strategy = t('Strategy','策略')
  const money = t('Currency','币种')
  const shares = t('Shares','股数')
  const fees = t('Fees','费用')
  const order = t('Order ID','订单号')
  const route = t('Instrument')
  const price = t('Price','价格')
  const tables = [
    [t('Strategy results','策略表现'),'market',
      [strategy,money,t('Net P&L','净盈亏'),t('Return','收益率'),fees,t('Win rate','胜率'),t('Max drawdown','最大回撤')],
      metrics.map(m => [m.strategy,m.currency,amount(m.net_minor),percent(m.return_bps),
        amount(m.fees_minor),percent(m.win_rate_bps),percent(m.max_drawdown_bps)])],
    [t('Orders and risk checks','订单与风控'),'sources',
      [order,strategy,route,money,shares,price,t('State','状态'),t('Reason','原因'),'UTC'],
      orders.map(o => [o.order_id,o.strategy,o.route,o.currency,o.qty,amount(o.price_minor),
        o.status,o.reason || '—',stamp(o.at)])],
    [t('Booked fills','已入账成交'),'account',
      [t('Execution ID','成交号'),order,strategy,route,money,shares,price,fees,'UTC'],
      fills.map(f => [f.execution_id,f.order_id,f.strategy,f.route,f.currency,f.qty,
        amount(f.price_minor),amount(f.fee_minor),stamp(f.at)])],
    [t('Event log','事件日志'),'info',[t('Code','事件代码'),'UTC'],logs.map(l => [l.code,stamp(l.at)])],
  ]
  return <div className="stack">
    <Panel title={t('Cash, positions and quotes','资金、持仓与行情')} icon="account">
      <div className="books">
        {accounts.map(account => {
          const us = account.currency === 'USD'
          const id = us ? 'US-S' : 'HK-S'
          const quote = quotes.filter(q => q.route === id).sort((a,b) => b.at.localeCompare(a.at))[0]
          return <div className="book" key={id}>
            <h3>{t(us ? 'US stocks' : 'HK stocks')} · {id} · {account.currency}</h3>
            <dl>
              <div><dt>{t('Cash','现金')}</dt><dd>{amount(account.cash_minor)}</dd></div>
              <div><dt>{t('Position (shares)','持仓（股）')}</dt><dd>{account.shares}</dd></div>
              <div><dt>{t('Last quote','最近报价')}</dt><dd>{quote ? amount(quote.price_minor) : '—'}</dd></div>
            </dl>
            {quote ? stamp(quote.at) : <small>{t('Missing')}</small>}
          </div>
        })}
      </div>
    </Panel>
    {tables.map(([title,icon,headers,rows]) => <Panel key={icon} title={title} icon={icon}>
      <Grid label={title} headers={headers} rows={rows} empty={t('No records','暂无记录')}/>
      {icon === 'market' && <p className="quiet">{t('Local currencies only. A dash means unavailable.','按原币分列，横线表示暂无数据。')}</p>}
    </Panel>)}
  </div>
}
