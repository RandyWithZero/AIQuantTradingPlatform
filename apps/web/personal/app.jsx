import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {flushSync} from 'react-dom'
import {Desk,Panel,Sections} from './shell.jsx'
import {Ledger} from './ledger.jsx'
import {Backtest} from './backtest.jsx'
import {StrategyReplay} from './strategy-replay.jsx'
import {confirmedInputs} from './backtest.mjs'
import {BrokerSettings} from './broker-binding.jsx'
import {BrokerReports} from './broker-reports.jsx'
import {OptionTrial} from './option-trial.jsx'
import {OptionReplay} from './option-replay.jsx'
import {MAX_CONFIG_INTEGER,canApplyConfig,configConversions,configLimits,permitted,currency,hundredths,
  integerInput,integerFieldError,orderSizeError,modelLabel} from './state.mjs'
import {controller,controlNotice,readNotice,request,runStatus} from './control.mjs'
import {exitNotice,exitProblem,exitWarning,orderLabel,reasonLabel,sharesHeld} from './exit.mjs'

function OpeningDecision({data,t}) {
  const frame = data.first_frame
  if (!frame) return <p className="quiet">{t('openingUnknown')}</p>
  const buy = frame.action === 'BUY'
  const order = buy ? data.orders[0] : null
  const fields = [
    [t('modelDecision'),(buy ? t('buySignal') : t('holdSignal'))+' · '+frame.action],
    [t('executionResult'),order ? orderLabel(order.status,t) : t('noOpeningOrder')],
    [t('openingThreshold'),frame.min_move_bps],
    [t('openingModel'),modelLabel(frame.model,t)+' · '+frame.model],
    [t('openingPrice'),hundredths(frame.price_minor)+' '+frame.currency],
    [t('referencePrice'),hundredths(frame.reference_minor)+' '+frame.currency],
    [t('market'),frame.route],
    [t('openingAt'),<time dateTime={frame.at}>{frame.at.replace('T',' ').replace('Z','')}</time>],
  ]
  if (order?.reason) fields.push([t('reason'),reasonLabel(order.reason,t)+' · '+order.reason])
  if (order) fields.push([t('orderId'),order.order_id])
  return <dl>{fields.map(([label,value]) =>
    <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
}

function Configuration({data,t,disabled,draft}) {
  const current = data.config
  const form = draft?.config ?? current
  const legacyThreshold = !Object.hasOwn(form,'min_move_bps')
  const conversions = configConversions(data,draft,t)
  const {lockedRoute,stopCap} = configLimits(data)
  const aboveLimit = stopCap !== null && Number.isSafeInteger(form.stop_loss_bps) && form.stop_loss_bps > stopCap
  const canSave = !disabled && !!draft && canApplyConfig(data,form)
  function change(key,value) {
    desk.edit(current,key,value)
  }
  // Display the engine default without adding a key to the saved settings or draft.
  const displayed = key => key === 'min_move_bps' && legacyThreshold ? 0 : form[key]
  function field(key) {
    // Compare text on restore, even if the browser would coerce the old edit to the same number.
    return {name:key,value:String(displayed(key)),onChange:event => {
      const value = event.target.value
      change(key,event.target.type === 'number' ? integerInput(value) : value)
    }}
  }
  const lot = form.route === 'HK-S' ? 100 : 1
  const sizeError = orderSizeError(form.qty,form.route,t)
  const numbers = [
    ['max_shares',t('positionLimit'),MAX_CONFIG_INTEGER],
    ['max_order_minor',t('orderCap')+' · '+currency[form.route],MAX_CONFIG_INTEGER],
    ['stop_loss_bps',t('stopLoss'),stopCap ?? 10000,stopCap !== null ? 'stop-limit' : undefined],
    ['min_move_bps',t('signalThreshold'),10000,legacyThreshold ? 'legacy-threshold' : undefined],
  ]
  return <Panel id="strategy" title={t('settings')} icon="market">
    <p className="quiet" id="opening-rule">{t('openingRule')}</p>
    <div id="opening-decision">
      <h3>{t('openingTitle')}</h3>
      <OpeningDecision data={data} t={t}/>
    </div>
    <form onSubmit={e => {
      e.preventDefault()
      if (canSave) desk.update(draft)
    }}>
      <fieldset disabled={disabled}>
        <label>{t('strategy')}<input name="strategy" value={form.strategy} readOnly/></label>
        <label>{t('model')}<select {...field('model')}>
          <option value="offline">{modelLabel('offline',t)}</option>
          <option value="hold_only">{modelLabel('hold_only',t)}</option>
        </select></label>
        <label>{t('market')}<select {...field('route')} disabled={!!lockedRoute}
          aria-describedby={lockedRoute ? 'market-lock' : undefined}>
          <option value="US-S">{t('usStocks')} · USD</option>
          <option value="HK-S">{t('hkStocks')} · HKD</option>
        </select></label>
        <div>
          <label htmlFor="order-size">{t('orderSize')} · {t('lot')} {lot}</label>
          {sizeError && <p id="order-lot-error" className="position-warning" role="status">{sizeError}</p>}
          <input id="order-size" type="number" min={lot} step={lot} required max={MAX_CONFIG_INTEGER}
            aria-describedby={sizeError ? 'order-lot-error' : undefined}
            aria-invalid={sizeError ? true : undefined} {...field('qty')}/>
        </div>
        {numbers.map(([key,label,max,description]) => {
          const id = 'config-'+key
          const hint = conversions[key] && id+'-converted'
          const capped = key === 'stop_loss_bps' && aboveLimit
          const message = !capped && integerFieldError(key,displayed(key),form.route,t,stopCap)
          const error = message ? id+'-error' : undefined
          return <div key={key}>
            <label htmlFor={id}>{label}</label>
            {hint && <small id={hint} className="config-value">{conversions[key]}</small>}
            {message && <p id={error} className="position-warning" role="status">{message}</p>}
            <input id={id} type="number" min={key === 'min_move_bps' ? 0 : 1} step={1} required max={max}
              aria-describedby={[description,hint].filter(Boolean).join(' ') || undefined}
              aria-errormessage={error}
              aria-invalid={capped || !!error || undefined}
              {...field(key)}/>
          </div>
        })}
        <button type="submit" disabled={!canSave}>{t('apply')}</button>
        <button type="button" disabled={!draft} onClick={() => desk.edit(current,null)}>{t('discard')}</button>
        {lockedRoute && form.route !== lockedRoute &&
          <button type="button" onClick={() => change('route',lockedRoute)}>{t('restoreMarket')}</button>}
      </fieldset>
      {legacyThreshold && <p id="legacy-threshold" className="quiet">{t('legacyThreshold')}</p>}
      {lockedRoute && <p id="market-lock" className="quiet">{t('marketLocked')} {lockedRoute}</p>}
      {stopCap !== null && <p id="stop-limit" className={aboveLimit ? 'position-warning' : 'quiet'} role="status">
        {aboveLimit && t('aboveLimit')+' '}{t('stopLimit')} {stopCap}
      </p>}
    </form>
  </Panel>
}

function ExitPosition({data,t,disabled}) {
  const [input,setInput] = useState('')
  const qty = integerInput(input)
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
            aria-invalid={(problem === 'QUANTITY_INVALID' && input !== '') || undefined}
            onChange={event => setInput(event.target.value)}/>
        </label>
        {problem && (input || !held) && <p role="status">{reasonLabel(problem,t)}</p>}
        <p className="quiet">{t('saleNote')}</p>
        <button type="submit" disabled={!!problem}>{t('submitSale')}</button>
      </fieldset>
    </form>
  </Panel>
}

function Workspace({data,readError,action,outcome,reason,busy,can,canPause,exitPending,exitUsed,exitCheck,draft,draftLost,t,source}) {
  const dirty = !!draft
  const warning = exitWarning(exitPending,outcome,t)
  const notice = exitNotice({data,action,outcome,exitPending,exitUsed,exitCheck},t)
  const status = runStatus({data,busy,action,outcome},t)
  const receipt = controlNotice({action,outcome,reason},t)
  const readFailure = readNotice(readError,t)
  const run = key => desk.update({action:key})
  return <>
    <aside className="desk-rail">
      <button type="button" className="stop" disabled={!can('stop')} onClick={() => run('stop')}>{t('stop')}</button>
      {data && <Sections t={t}/>}
    </aside>
    <div className={'state'+(!data || ['REVIEW','STOPPED'].includes(data.status) ? ' fault' : '')}>
      <strong role="status">{status.title}</strong>
      <div className="actions">
        <button disabled={busy} onClick={() => desk.update()}>{t('refresh')}</button>
        <button className="primary" disabled={!can('start') || dirty}
          onClick={() => desk.update({action:'start',config:data.config})}>{t('start')}</button>
        <button disabled={!canPause} onClick={() => run('pause')}>{t('pause')}</button>
      </div>
      {data?.status === 'RUNNING' && <p id="leave-running" role="status">
        {canPause ? t('leaveRunning') : t('leavePauseUnavailable')}
      </p>}
      {status.warning && <p id="verify-run" role="status">{status.warning}</p>}
      {readFailure && <p role="status">{readFailure}</p>}
      {receipt && <p role="status">{receipt}</p>}
      {draftLost && <p role="status">{t('draftLost')}</p>}
      {notice && <p role="status">{notice}</p>}
      {warning && <p className="position-warning" role="alert">{warning}</p>}
      {dirty && <p className="quiet">{t('dirty')}</p>}
    </div>
    {data && <div className="desk">
      <div className="stack">
        <Configuration data={data} t={t} draft={draft} disabled={!can('configure')}/>
        <p className="quiet">{t('editHint')}</p>
        {permitted(data,'exit') && <ExitPosition key={data.exit_id} data={data} t={t}
          disabled={dirty || exitUsed || !can('exit')}/>}
        {source && <StrategyReplay config={data.config} busy={busy} t={t}/>}
      </div>
      <Ledger data={data} t={t}/>
    </div>}
  </>
}

const root = createRoot(document.getElementById('app'))
const desk = controller(request,snapshot => {
  const source = confirmedInputs(snapshot)
  const {data,stopAllowed,exitPending,action,outcome} = snapshot
  const pending = outcome === 'pending'
  const can = key => (key === 'stop' ? stopAllowed : permitted(data,key)) && (!exitPending || key === 'stop') &&
    (!pending || (key === 'stop' && action !== 'stop'))
  const canPause = can('pause')
  // Replace the whole workspace (including in-flight replay state) on a confirmed change.
  const key = JSON.stringify(snapshot.data?.config)
  flushSync(() => root.render(<Desk>{t => <>
    <Workspace key={key} {...snapshot} t={t} source={source} can={can} canPause={canPause}/>
    <Backtest t={t} source={source} busy={snapshot.busy} status={data?.status} canPause={canPause}/>
    {snapshot.data && <BrokerReports t={t}/>}
    {snapshot.data && <OptionReplay t={t}/>}
    {snapshot.data && <OptionTrial t={t}/>}
    {snapshot.data && <BrokerSettings t={t}/>}
  </>}</Desk>))
})
document.addEventListener('visibilitychange',() => document.hidden ? desk.suspend() : desk.resume())
window.addEventListener('pagehide',desk.suspend)
window.addEventListener('pageshow',() => { if (!document.hidden) desk.resume() })
if (!document.hidden) desk.update()
else desk.suspend()
setInterval(() => desk.update(),2000)
