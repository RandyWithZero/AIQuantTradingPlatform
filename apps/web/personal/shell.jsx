import {useLayoutEffect,useState} from 'react'
import {languagePreference,translate,zh} from '../src/locale.ts'
import {Icon} from '../src/Navigation.tsx'
import './desk.css'

const preference = languagePreference(() => window.localStorage)

export function Desk({children}) {
  const [locale,setLocale] = useState(preference.locale)
  const t = (en,cn) => locale === 'en' ? en : cn ?? (Object.hasOwn(zh,en) ? translate(locale,en) : en)
  const title = t('Simulation desk','模拟工作台')
  useLayoutEffect(() => {
    document.documentElement.lang = locale
    document.title = 'QuantLab · '+title
  },[locale,title])
  function select(next) {
    preference.select(next)
    setLocale(preference.locale)
  }
  return <>
    <header><div className="rail">
      <strong><svg width="32" height="26" viewBox="0 0 32 26" aria-hidden="true">
        <path d="M1 22 12 4h7L8 22zm11 0 7-11 4 6-3 5zm12 0 3-5 4 5z" fill="currentColor"/>
      </svg>QuantLab</strong>
      <span className="tag">{t('Synthetic only','仅合成模拟')}</span>
      <div role="group" className="languages" aria-label={t('Language')}>
        {['zh-CN','en'].map(key => <button key={key} lang={key} aria-pressed={locale === key}
          onClick={() => select(key)}>{key === 'en' ? 'English' : '简体中文'}</button>)}
      </div>
    </div></header>
    <main>
      <div className="intro"><h1>{title}</h1>
        <span>{t('Local simulator · Live and options trading disabled','本地模拟器 · 实盘与期权交易已禁用')}</span>
      </div>
      {preference.unavailable && <p role="status">{t('Language preference cannot be saved')}</p>}
      {children(t,locale)}
      <footer>{t('US options')} · {t('HK options')} — {t('Disabled')}　/　{t('Broker link')} — {t('Not connected')}</footer>
    </main>
  </>
}

export function Panel({title,icon,children}) {
  return <section aria-label={title}>
    <h2><Icon name={icon}/>{title}</h2>
    {children}
  </section>
}

export function Grid({label,headers,rows,empty}) {
  return rows.length ? <table aria-label={label}>
    <thead><tr>{headers.map((text,i) => <th key={i} scope="col">{text}</th>)}</tr></thead>
    <tbody>{rows.map((row,i) => <tr key={i}>{row.map((value,j) =>
      <td key={j} data-label={headers[j]}><span>{value}</span></td>)}</tr>)}</tbody>
  </table> : <p className="quiet">{empty}</p>
}
