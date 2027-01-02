import {Icon, Navigation} from './Navigation.tsx'
import { decimal, translate, type Message, type pageLanguage } from './locale.ts'
import { type Display, ledgerLabels, quoteAge, expiry } from './status.ts'

const markets = [
  ['US stocks', 'USD', 'shares', 'Not connected'],
  ['US options', 'USD', 'contracts', 'Disabled'],
  ['HK stocks', 'HKD', 'shares', 'Not connected'],
  ['HK options', 'HKD', 'contracts', 'Disabled'],
] as const
const signals = ['Broker link', 'Risk usage', 'Kill switch', 'Last reconciliation', 'Order timeline'] as const

function Item({name, value}: {name: string, value: string}) {
  return <div><dt>{name}</dt><dd>{value}</dd></div>
}

// Only the isolated test bundle supplies clock vectors. No market feed exists.
type ClockVector = {
  now: number
  quotes: Partial<Record<typeof markets[number][0], number>>
}
export function Status({state, clock, language, beforeNavigate, prefix=''}: {
  prefix?: '' | 'peer-'
  beforeNavigate: () => void
  state: Display, clock?: ClockVector, language: ReturnType<typeof pageLanguage>
}) {
  const {locale, unavailable} = language.preference
  const t = (key: Message) => translate(locale, key)
  const number = (value: string) => decimal(locale, value)
  const cash = (code: string) => t('{currency} cash').replace('{currency}', code)
  const {snapshot: data, label} = state
  const informational = label === 'No snapshot' || label === 'Awaiting snapshot'
    || label === 'Verified synthetic snapshot'
  return <>
    <header><div className="bar">
      <strong><svg width="32" height="26" viewBox="0 0 32 26" aria-hidden="true">
        <path d="M1 22 12 4h7L8 22zm11 0 7-11 4 6-3 5zm12 0 3-5 4 5z" fill="currentColor"/>
      </svg>QuantLab</strong>
      <b>SIMULATOR / A</b><span>{t('Read only')}</span>
      <div className="languages" role="group" aria-label={t('Language')}>
        <button type="button" lang="zh-CN" aria-pressed={locale === 'zh-CN'}
          onClick={() => language.select('zh-CN')}>简体中文</button>
        <i aria-hidden="true">/</i>
        <button type="button" lang="en" aria-pressed={locale === 'en'}
          onClick={() => language.select('en')}>English</button>
      </div>
      {unavailable && <small>{t('Language preference cannot be saved')}</small>}
    </div></header>
    <div className="workspace">
      <Navigation locale={locale} beforeNavigate={beforeNavigate} prefix={prefix}/>
      <main>
        <div className="intro"><h1 id={prefix+'account'} tabIndex={-1}>{t('Account snapshot')}</h1><span>{t('LOCAL_SIM · Synthetic sample')}</span></div>
        <p role="status" className={informational ? 'notice' : 'error'}>
          <Icon name={informational ? 'info' : 'warning'}/>{t(label)}</p>
        {data && <section aria-label={t('Account values')} className="book">
          <dl className="cash">
            <Item name={cash('USD')} value={number(data.cash.USD)}/>
            <Item name={cash('HKD')} value={data.cash.HKD === undefined ? t('Not provided') : number(data.cash.HKD)}/>
            {Object.entries(data.cash).filter(([code]) => code !== 'USD' && code !== 'HKD')
              .map(([code, amount]) => <Item key={code} name={cash(code)} value={number(amount)}/>)}
            <Item name={t('USD available')} value={number(data.available_usd)}/>
            <Item name={t('USD reserved')} value={number(data.reserved_usd)}/>
          </dl>
          <dl className="position">
            <Item name={t('Instrument')} value={data.position.instrument_id}/>
            <Item name={t('Quantity')} value={t('{quantity} shares').replace('{quantity}', number(data.position.qty))}/>
            <Item name={t('Booking batches')} value={number(String(data.batch_count))}/>
            <Item name={t('Ledger status')} value={t(ledgerLabels[data.status])}/>
          </dl>
          {data.hold
            ? <p role="alert" className="error"><Icon name="warning"/>{t('Hold reason · {reason}').replace('{reason}', data.hold)}</p>
            : <p className="hold">{t('Hold reason · {reason}').replace('{reason}', t('None reported'))}</p>}
          <p className="note">{t('FX time unknown · No combined valuation · SYNTH has no market assignment')}</p>
        </section>}
        <section aria-labelledby={prefix+'market'}>
          <h2 tabIndex={-1} id={prefix+'market'}>{t('Market evidence')}</h2>
          <div className="columns" aria-hidden="true"><span>{t('Market')}</span><span>{t('Quote age')}</span>
            <span>{t('Integration test')}</span><span>{t('Feature')}</span></div>
          {markets.map(([name, currency, unit, feature]) =>
            <article aria-label={t(name)} key={name}>
              <h3>{t(name)}<small>{currency} · {t(unit)}</small></h3>
              <span><em>{t('Quote age')}</em>{t(quoteAge(clock?.now, clock?.quotes[name]))}</span>
              <span><em>{t('Integration test')}</em>{t('Not run')}</span>
              <span className={feature === 'Disabled' ? 'disabled' : ''}><em>{t('Feature')}</em>
                <Icon name={feature === 'Disabled' ? 'disabled' : 'disconnected'}/>{t(feature)}</span>
            </article>)}
        </section>
        <section aria-labelledby={prefix+'sources'}>
          <h2 tabIndex={-1} id={prefix+'sources'}>{t('Unconnected sources')}</h2>
          <dl className="signals">
            {signals.map(name => <Item key={name} name={t(name)} value={t('Unknown')}/>)}
            <Item name={t('Authorization expiry')} value={t(expiry())}/>
          </dl>
        </section>
        <footer>{t('Offline sample · v1.0.0 · Live trading and options disabled')}</footer>
      </main>
    </div>
  </>
}
