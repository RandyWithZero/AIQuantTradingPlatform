import {useRef, useState} from 'react'
import {translate, type Locale} from './locale.ts'

const paths = {
  account:'M3 5h18v14H3z M3 10h18 M7 15h4',
  market:'M3 4v16h18 M7 16v-5 M12 16V6 M17 16V9',
  sources:'M3 5h18v5H3z M3 14h18v5H3z M7 7v1 M7 16v1',
  menu:'M3 5h18 M3 12h18 M3 19h18',
  close:'M5 5l14 14 M5 19 19 5',
  warning:'M12 3 2 21h20z M12 9v5 M12 17v.5',
  info:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M12 11v6 M12 7v.5',
  disabled:'M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0 M5 19 19 5',
  disconnected:'M8 10l-3 3a5 5 0 0 0 6 6l3-3 M16 14l3-3a5 5 0 0 0-6-6l-3 3 M3 3l18 18',
}
export function Icon({name}: {name: keyof typeof paths}) {
  return <svg width="20" height="20" viewBox="0 0 24 24" aria-hidden="true"
    fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <path d={paths[name]}/>
  </svg>
}

const sections = [
  ['account','Account snapshot'], ['market','Market evidence'], ['sources','Unconnected sources'],
] as const

export function locateSection(id: typeof sections[number][0], beforeNavigate: () => void, select: () => void, prefix: '' | 'peer-' = '') {
  beforeNavigate()
  const target = document.getElementById(prefix+id)
  if (!target) return
  select()
  target.focus({preventScroll:true})
  target.scrollIntoView({block:'start'})
}

// Keep navigation local. Changing the URL fragment would change the synthetic
// reader on reload. No snapshot or authority enters this component.
export function Navigation({locale, beforeNavigate, prefix=''}: {locale: Locale, beforeNavigate: () => void, prefix?: '' | 'peer-'}) {
  const [current,setCurrent] = useState('account')
  const [open,setOpen] = useState(false)
  const toggle = useRef<HTMLButtonElement>(null)
  const label = translate(locale, 'Page sections')
  return <nav aria-label={label} onKeyDown={event => {
    if (event.key === 'Escape' && open && toggle.current?.offsetWidth) {
      beforeNavigate()
      setOpen(false)
      toggle.current.focus()
    }
  }}>
    <button type="button" ref={toggle} aria-expanded={open} aria-controls={prefix+'sections'}
      onClick={() => {
        beforeNavigate()
        setOpen(!open)
      }}>
      <Icon name={open ? 'close' : 'menu'}/>{label}
    </button>
    <div id={prefix+'sections'}>
      {sections.map(([id,key]) =>
        <button type="button" key={id} aria-controls={prefix+id}
          aria-current={current === id ? 'location' : undefined}
          onClick={() => locateSection(id, beforeNavigate, () => {
            setCurrent(id)
            setOpen(false)
          },prefix)}>
          <Icon name={id}/>{translate(locale,key)}
        </button>)}
    </div>
  </nav>
}
