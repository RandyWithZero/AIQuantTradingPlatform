import {useState} from 'react'
import {createRoot} from 'react-dom/client'
import {flushSync} from 'react-dom'
import {Desk,Panel} from './shell.jsx'
import {Ledger} from './ledger.jsx'
import {Backtest} from './backtest.jsx'
import {permitted,validConfig,currency,stoppedLabel} from './state.mjs'
import {controller,request} from './control.mjs'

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
    ['qty',t('Order size (shares)','每单股数')+' · '+t('Lot','每手')+' '+lot],
    ['max_shares',t('Position limit (shares)','持仓上限（股）')],
    ['max_order_minor',t('Order cap (local cents)','单笔限额（本币分）')+' · '+currency[form.route]],
    ['stop_loss_bps',t('Stop loss (bps)','止损（基点）')],
  ]
  if (Object.hasOwn(current,'min_move_bps'))
    numbers.push(['min_move_bps',t('Signal threshold (bps)','信号阈值（基点）')])
  return <Panel title={t('Strategy settings','策略配置')} icon="market">
    <form onSubmit={e => {
      e.preventDefault()
      if (!disabled && dirty && validConfig(form)) save(form)
    }}>
      <fieldset disabled={disabled}>
        <label>{t('Strategy','策略')}<input value={form.strategy} readOnly/></label>
        <label>{t('Model','模型')}<select {...field('model')}>
          <option value="offline">{t('Offline model','离线模型')}</option>
        </select></label>
        <label>{t('Market')}<select {...field('route')}>
          <option value="US-S">{t('US stocks')} · USD</option>
          <option value="HK-S">{t('HK stocks')} · HKD</option>
        </select></label>
        {numbers.map(([key,label]) => <label key={key}>{label}
          <input type="number" min={key === 'min_move_bps' ? 0 : key === 'qty' ? lot : 1}
            step={key === 'qty' ? lot : 1} required max={key.endsWith('_bps') ? 10000 : undefined}
            {...field(key)}/>
        </label>)}
        <button type="submit" disabled={!dirty || !validConfig(form)}>{t('Apply settings','应用配置')}</button>
      </fieldset>
    </form>
  </Panel>
}

function Workspace({data,action,outcome,busy,t}) {
  const [dirty,setDirty] = useState(false)
  const pending = outcome === 'pending'
  const state = {
    PAUSED:t('Paused','已暂停'), RUNNING:t('Running','自动运行中'), STOPPED:stoppedLabel(data,t),
    COMPLETE:t('Replay complete','回放结束'), REVIEW:t('Reconciliation required','等待对账'),
  }
  const labels = {
    start:t('Start','自动运行'),pause:t('Pause','暂停'),stop:t('Emergency stop','紧急停止'),
    configure:t('Apply settings','应用配置'),
  }
  const results = {
    pending:t('Request pending','请求中'), confirmed:t('Confirmed','已确认'),
    halted:t('Stop loss triggered before resuming','恢复前触发止损'),
    denied:t('Request failed · rejected','请求失败 · 已拒绝'),
    unknown:t('Outcome unknown. Check the state before continuing.','结果未知，请先核对状态。'),
    scope:t('Unverified environment or permissions','环境或权限未核实'),
  }
  const run = key => desk.update({action:key})
  const can = key => permitted(data,key) && (!pending || (key === 'stop' && action !== 'stop'))
  return <>
    <div className={'state'+(!data || ['REVIEW','STOPPED'].includes(data.status) ? ' fault' : '')}>
      <strong role="status">{data ? 'SIMULATOR / A · '+state[data.status] :
        busy ? t('Reading state','正在读取') : t('State unavailable','状态不可用')}</strong>
      <div className="actions">
        <button disabled={busy} onClick={() => desk.update()}>{t('Refresh','刷新')}</button>
        <button className="primary" disabled={!can('start') || dirty} onClick={() => run('start')}>{labels.start}</button>
        <button disabled={!can('pause')} onClick={() => run('pause')}>{labels.pause}</button>
        <button className="stop" disabled={!can('stop')} onClick={() => run('stop')}>{labels.stop}</button>
        {data && <a href="#backtest">{t('Offline backtest','离线回测')}</a>}
      </div>
      {outcome && <p role="status">{action && labels[action]+' · '}{results[outcome]}</p>}
      {dirty && <p className="quiet">{t('Apply your changes before starting.','配置尚未应用，请先保存再启动。')}</p>}
    </div>
    {data && <div className="desk">
      <div className="stack">
        <Configuration current={data.config} t={t} dirty={dirty} setDirty={setDirty}
          save={config => desk.update({action:'configure',config})} disabled={!can('configure')}/>
        <p className="quiet">{t('Edit while paused. 100 bps = 1%.','暂停时可修改。100 基点为 1%。')}</p>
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
  </>}</Desk>))
})
document.addEventListener('visibilitychange',() => document.hidden ? desk.suspend() : desk.resume())
window.addEventListener('pagehide',desk.suspend)
window.addEventListener('pageshow',() => { if (!document.hidden) desk.resume() })
if (!document.hidden) desk.update()
else desk.suspend()
setInterval(() => desk.update(),2000)
