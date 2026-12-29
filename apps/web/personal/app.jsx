import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {flushSync} from 'react-dom'
import {Desk,Panel,Sections} from './shell.jsx'
import {Ledger} from './ledger.jsx'
import {Backtest} from './backtest.jsx'
import {BrokerReports} from './broker-reports.jsx'
import {permitted,validConfig,currency,stoppedLabel} from './state.mjs'
import {controller,request} from './control.mjs'
import {exitProblem,exitWarning,reasonLabel,sharesHeld} from './exit.mjs'

function Configuration({current,t,disabled,save,dirty,setDirty}) {
  const [form,setForm] = useState(current)
  function field(key) {
    return {value:form[key],onChange:event => {
      const value = event.target.value
      const next = {...form,[key]:event.target.type === 'number' && value ? Number(value) : value}
      setForm(next)
      setDirty(Object.keys(next).some(k => next[k] !== current[k]))
    }}
  }
  const lot = form.route === 'HK-S' ? 100 : 1
  const numbers = [
    ['qty',t('orderSize')+' · '+t('lot')+' '+lot],
    ['max_shares',t('positionLimit')],
    ['max_order_minor',t('orderCap')+' · '+currency[form.route]],
    ['stop_loss_bps',t('stopLoss')],
  ]
  if (Object.hasOwn(current,'min_move_bps'))
    numbers.push(['min_move_bps',t('signalThreshold')])
  return <Panel id="strategy" title={t('settings')} icon="market">
    <form onSubmit={e => {
      e.preventDefault()
      if (!disabled && dirty && validConfig(form)) save(form)
    }}>
      <fieldset disabled={disabled}>
        <label>{t('strategy')}<input value={form.strategy} readOnly/></label>
        <label>{t('model')}<select {...field('model')}>
          <option value="offline">{t('offlineModel')}</option>
        </select></label>
        <label>{t('market')}<select {...field('route')}>
          <option value="US-S">{t('usStocks')} · USD</option>
          <option value="HK-S">{t('hkStocks')} · HKD</option>
        </select></label>
        {numbers.map(([key,label]) => <label key={key}>{label}
          <input type="number" min={key === 'min_move_bps' ? 0 : key === 'qty' ? lot : 1}
            step={key === 'qty' ? lot : 1} required max={key.endsWith('_bps') ? 10000 : undefined}
            {...field(key)}/>
        </label>)}
        <button type="submit" disabled={!dirty || !validConfig(form)}>{t('apply')}</button>
      </fieldset>
    </form>
  </Panel>
}

function ExitPosition({data,t,disabled}) {
  const [input,setInput] = useState('')
  const qty = Number(input)
  const route = data.config.route
  const lot = route === 'HK-S' ? 100 : 1
  const held = sharesHeld(data)
  const problem = exitProblem(data,qty)
  return <Panel title={t('reduce')} icon="account">
    <form onSubmit={event => {
      event.preventDefault()
      if (disabled || problem) return
      setInput('')
      desk.update({action:'exit',exit_id:data.exit_id,qty})
    }}>
      <fieldset disabled={disabled || held === 0}>
        <strong>{route} · {currency[route]} · {t('remaining')} {held}</strong>
        <label>{t('sellSize')}
          <input type="number" required min={lot} max={held} step={lot} value={input}
            onChange={event => setInput(event.target.value)}/>
        </label>
        {problem && (input || !held) && <p role="status">{reasonLabel(problem,t)}</p>}
        <p className="quiet">{t('saleNote')}</p>
        <button type="submit" disabled={!!problem}>{t('submitSale')}</button>
      </fieldset>
    </form>
  </Panel>
}

function Workspace({data,action,outcome,reason,busy,exitPending,exitUsed,t}) {
  const [dirty,setDirty] = useState(false)
  const pending = outcome === 'pending'
  const warning = exitWarning(exitPending,outcome,t)
  const state = {
    PAUSED:t('paused'), RUNNING:t('running'), STOPPED:stoppedLabel(data,t),
    COMPLETE:t('complete'), REVIEW:t('review'),
  }
  const labels = {
    start:t('start'),pause:t('pause'),stop:t('stop'),
    configure:t('apply'),
    exit:t('reduce'),
  }
  const results = {
    pending:t('pending'), confirmed:t('confirmed'),
    filled:t('booked'),
    rejected:t('rejectedSale')+' · '+reasonLabel(reason,t),
    halted:action === 'exit' ? t('priorityStop') :
      t('resumeStop'),
    denied:t('requestFailed'),
    unknown:t('outcomeUnknown'),
    scope:t('scope'),
  }
  const run = key => desk.update({action:key})
  const can = key => permitted(data,key) && (!exitPending || key === 'stop') &&
    (!pending || (key === 'stop' && action !== 'stop'))
  return <>
    <aside className="desk-rail">
      <button type="button" className="stop" disabled={!can('stop')} onClick={() => run('stop')}>{labels.stop}</button>
      {data && <Sections t={t}/>}
    </aside>
    <div className={'state'+(!data || ['REVIEW','STOPPED'].includes(data.status) ? ' fault' : '')}>
      <strong role="status">{data ? 'SIMULATOR / A · '+state[data.status] :
        busy ? t('reading') : t('unavailable')}</strong>
      <div className="actions">
        <button disabled={busy} onClick={() => desk.update()}>{t('refresh')}</button>
        <button className="primary" disabled={!can('start') || dirty} onClick={() => run('start')}>{labels.start}</button>
        <button disabled={!can('pause')} onClick={() => run('pause')}>{labels.pause}</button>
      </div>
      {outcome && !(exitPending && action === 'exit' && outcome === 'unknown') &&
        <p role="status">{action && labels[action]+' · '}{results[outcome]}</p>}
      {warning && <p className="position-warning" role="alert">{warning}</p>}
      {dirty && <p className="quiet">{t('dirty')}</p>}
    </div>
    {data && <div className="desk">
      <div className="stack">
        <Configuration current={data.config} t={t} dirty={dirty} setDirty={setDirty}
          save={config => desk.update({action:'configure',config})} disabled={!can('configure')}/>
        <p className="quiet">{t('editHint')}</p>
        {permitted(data,'exit') && <ExitPosition key={data.exit_id} data={data} t={t}
          disabled={dirty || exitUsed || !can('exit')}/>}
      </div>
      <Ledger data={data} t={t}/>
    </div>}
  </>
}

const root = createRoot(document.getElementById('app'))
const desk = controller(request,snapshot => {
  const key = JSON.stringify(snapshot.data?.config)
  flushSync(() => root.render(<Desk>{t => <>
    <Workspace key={key} {...snapshot} t={t}/>
    {snapshot.data && <Backtest t={t}/>}
    {snapshot.data && <BrokerReports t={t}/>}
  </>}</Desk>))
})
document.addEventListener('visibilitychange',() => document.hidden ? desk.suspend() : desk.resume())
window.addEventListener('pagehide',desk.suspend)
window.addEventListener('pageshow',() => { if (!document.hidden) desk.resume() })
if (!document.hidden) desk.update()
else desk.suspend()
setInterval(() => desk.update(),2000)
