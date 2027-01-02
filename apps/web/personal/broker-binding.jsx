import {useLayoutEffect,useState} from 'react'
import {Panel} from './shell.jsx'
import {bindingReader} from './broker-binding.mjs'

function Account({t}) {
  const [{view,error,pending},paint] = useState({pending:true})
  const [reader] = useState(() => bindingReader(paint))
  useLayoutEffect(() => {
    reader.read()
    return reader.cancel
  },[reader])

  const broker = id => id === 'IBKR' ? id : t('tigerBroker')
  const {source,state,flow_id,option_id,binding_id} = view ?? {}
  const step = state === 'CHOOSING' || state === 'CONFIRMING'
  const message = error === 'stale' ? t('bindingStale') : error === 'storage' ? t('bindingStorage') :
    error === 'denied' ? t('bindingDenied') : t('bindingUnknown')
  return <>
    {error && <p role="alert">{message}</p>}
    <div role="status">
      {pending && t('bindingPending')}
      {state === 'UNBOUND' && t('bindingEmpty')}
      {state === 'CHOOSING' && <strong>{broker(source)} · {t('bindingChoose')}</strong>}
      {state === 'CONFIRMING' && <strong>{t('bindingReview')} · {broker(source)} · {view.label}</strong>}
      {state === 'SIMULATED' && view.saved && <strong>{t('bindingSaved')} · {broker(source)} · {view.label}</strong>}
    </div>
    <div className="sample-controls">
      {state === 'UNBOUND' && view.sources.map(id =>
        <button type="button" key={id} onClick={() => reader.read({action:'authorize',source:id})}>
          {t('bindingAuthorize')} · {broker(id)}
        </button>)}
      {state === 'CHOOSING' && view.choices.map(item =>
        <button type="button" key={item.option_id}
          onClick={() => reader.read({action:'select',source,flow_id,option_id:item.option_id})}>
          {item.label}
        </button>)}
      {state === 'CONFIRMING' && <button type="button" className="primary"
        onClick={() => reader.read({action:'confirm',source,flow_id,option_id})}>{t('bindingConfirm')}</button>}
      {step && <button type="button" onClick={() => reader.read({action:'cancel',source,flow_id})}>
        {t('bindingCancel')}
      </button>}
      {state === 'SIMULATED' && <button type="button"
        onClick={() => reader.read({action:'unlink',source,binding_id})}>{t('bindingUnlink')}</button>}
      {!pending && <button type="button" onClick={() => reader.read()}>{t('bindingRead')}</button>}
    </div>
  </>
}

export function BrokerSettings({t}) {
  const [open,setOpen] = useState(false)
  return <div id="broker-settings">
    <Panel id="broker-settings" title={t('deskSettings')} icon="account">
      <button type="button" aria-expanded={open} aria-controls="broker-account" onClick={() => setOpen(!open)}>
        {t('brokerAccount')} <span aria-hidden="true">{open ? '−' : '+'}</span>
      </button>
      <div id="broker-account" hidden={!open}>
        <p className="quiet">{t('bindingScope')}</p>
        <p>{t('bindingOffline')} · {t('bindingDisabled')}</p>
        {open && <Account t={t}/>}
      </div>
    </Panel>
  </div>
}
