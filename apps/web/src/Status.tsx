import { type Display, ledgerLabels, quoteAge, expiry } from './status.ts'

const markets = [
  ['US stocks', 'USD', 'shares', 'Not connected'],
  ['US options', 'USD', 'contracts', 'Disabled'],
  ['HK stocks', 'HKD', 'shares', 'Not connected'],
  ['HK options', 'HKD', 'contracts', 'Disabled'],
] as const
const signals = ['Broker link', 'Risk usage', 'Kill switch', 'Last reconciliation', 'Order timeline']

function Item({name, value}: {name: string, value: string}) {
  return <div><dt>{name}</dt><dd>{value}</dd></div>
}

// Only the isolated test bundle supplies clock vectors. No market feed exists.
type ClockVector = {
  now: number
  quotes: Partial<Record<typeof markets[number][0], number>>
}
export function Status({state, clock}: {state: Display, clock?: ClockVector}) {
  const {snapshot: data, label} = state
  return <>
    <header><div className="bar">
      <strong><svg width="32" height="26" viewBox="0 0 32 26" aria-hidden="true">
        <path d="M1 22 12 4h7L8 22zm11 0 7-11 4 6-3 5zm12 0 3-5 4 5z" fill="currentColor"/>
      </svg>QuantLab</strong>
      <b>SIMULATOR / A</b><span>Read only</span>
    </div></header>
    <main>
      <div className="intro"><h1>Account snapshot</h1><span>LOCAL_SIM · Synthetic sample</span></div>
      <p role="status" className={data ? 'notice' : 'error'}>{label}</p>
      {data && <section aria-label="Account values" className="book">
        <dl className="cash">
          <Item name="USD cash" value={data.cash.USD}/>
          <Item name="HKD cash" value={data.cash.HKD ?? 'Not provided'}/>
          {Object.entries(data.cash).filter(([code]) => code !== 'USD' && code !== 'HKD')
            .map(([code, amount]) => <Item key={code} name={code+' cash'} value={amount}/>)}
          <Item name="USD available" value={data.available_usd}/>
          <Item name="USD reserved" value={data.reserved_usd}/>
        </dl>
        <dl className="position">
          <Item name="Instrument" value={data.position.instrument_id}/>
          <Item name="Quantity" value={data.position.qty+' shares'}/>
          <Item name="Booking batches" value={String(data.batch_count)}/>
          <Item name="Ledger status" value={ledgerLabels[data.status]}/>
        </dl>
        {data.hold
          ? <p role="alert" className="error">Hold reason · {data.hold}</p>
          : <p className="hold">Hold reason · None reported</p>}
        <p className="note">FX time unknown · No combined valuation · SYNTH has no market assignment</p>
      </section>}
      <section aria-labelledby="market">
        <h2 id="market">Market evidence</h2>
        <div className="columns" aria-hidden="true"><span>Market</span><span>Quote age</span>
          <span>Integration test</span><span>Feature</span></div>
        {markets.map(([name, currency, unit, feature]) =>
          <article aria-label={name} key={name}>
            <h3>{name}<small>{currency} · {unit}</small></h3>
            <span><em>Quote age</em>{quoteAge(clock?.now, clock?.quotes[name])}</span>
            <span><em>Integration test</em>Not run</span>
            <span className={feature === 'Disabled' ? 'disabled' : ''}><em>Feature</em>{feature}</span>
          </article>)}
      </section>
      <section aria-labelledby="sources">
        <h2 id="sources">Unconnected sources</h2>
        <dl className="signals">
          {signals.map(name => <Item key={name} name={name} value="Unknown"/>)}
          <Item name="Authorization expiry" value={expiry()}/>
        </dl>
      </section>
      <footer>Offline sample · v1.0.0 · Live trading and options disabled</footer>
    </main>
  </>
}
