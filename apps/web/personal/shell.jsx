import {useLayoutEffect,useRef,useState} from 'react'
import {languagePreference} from '../src/locale.ts'
import {Icon} from '../src/Navigation.tsx'
import {translator,languageNames} from './messages.mjs'
import './desk.css'

const preference = languagePreference(() => window.localStorage)

export function Desk({children}) {
  const [locale,setLocale] = useState(preference.locale)
  const t = translator(locale)
  const title = t('desk')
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
      <span className="tag">{t('synthetic')}</span>
      <div role="group" className="languages" aria-label={t('language')}>
        {['zh-CN','en'].map(key => <button key={key} lang={key} aria-pressed={locale === key}
          onClick={() => select(key)}>{languageNames[key]}</button>)}
      </div>
    </div></header>
    <main>
      <div className="intro"><h1>{title}</h1>
        <span>{t('scopeHint')}</span>
      </div>
      {preference.unavailable && <p role="status">{t('preferenceError')}</p>}
      <div className="workbench">{children(t,locale)}</div>
      <footer>{t('usOptions')} · {t('hkOptions')} — {t('disabled')}　/　{t('brokerLink')} — {t('disconnected')}</footer>
    </main>
  </>
}

export function Sections({t}) {
  const [current,setCurrent] = useState('strategy')
  const [open,setOpen] = useState(false)
  const toggle = useRef(null)
  const links = [
    ['strategy','market',t('settings')],
    ['positions','account',t('navCash')],
    ['performance','market',t('results')],
    ['orders','sources',t('navOrders')],
    ['events','info',t('log')],
    ['backtest','market',t('backtest')],
    ['broker-reports','sources',t('reports')],
    ['option-replay','market',t('optionReplay')],
    ['option-trial','market',t('optionTrial')],
    ['broker-settings','account',t('deskSettings')],
  ]
  function visit(event,id) {
    event.preventDefault()
    const heading = document.getElementById(id+'-title')
    if (!heading) return
    setCurrent(id)
    setOpen(false)
    heading.focus({preventScroll:true})
    heading.scrollIntoView({block:'start'})
  }
  return <nav aria-label={t('sections')}
    onBlur={event => {
      if (!event.currentTarget.contains(event.relatedTarget)) setOpen(false)
    }}
    onKeyDown={event => {
      if (event.key === 'Escape' && open && toggle.current.offsetWidth) {
        setOpen(false)
        toggle.current.focus()
      }
    }}>
    <button type="button" className="section-toggle" ref={toggle} aria-expanded={open}
      aria-controls="desk-links" onClick={() => setOpen(!open)}>
      <Icon name={open ? 'close' : 'menu'}/>{t('sections')}
    </button>
    <div id="desk-links">
      {links.map(([key,icon,label]) => <a key={key} href={'#'+key+'-title'} aria-controls={key+'-title'}
        aria-current={current === key ? 'location' : undefined} onClick={event => visit(event,key)}>
        <Icon name={icon}/>{label}
      </a>)}
    </div>
  </nav>
}

export function Panel({id,title,icon,children}) {
  return <section aria-label={title}>
    <h2 id={id && id+'-title'} tabIndex={id ? -1 : undefined}><Icon name={icon}/>{title}</h2>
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
