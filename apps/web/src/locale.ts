export type Locale = 'zh-CN' | 'en'
export const preferenceKey = 'quantlab.language'

// English keys also preserve the existing reader's exact display vocabulary.
export const zh = {
  'QuantLab · Offline account sample': 'QuantLab · 离线账户样例',
  'Page sections': '页面导航',
  'Language': '语言',
  'Language preference cannot be saved': '无法保存语言偏好',
  'Read only': '只读',
  'Account snapshot': '账户快照',
  'LOCAL_SIM · Synthetic sample': 'LOCAL_SIM · 合成样例',
  'No snapshot': '暂无快照',
  'Awaiting snapshot': '等待快照',
  'Verified synthetic snapshot': '合成快照已核验',
  'Snapshot age unknown': '快照时效未知',
  'Read denied': '拒绝读取',
  'Invalid source or scope': '来源或范围无效',
  'HOLD · Read failed': 'HOLD · 读取失败',
  'Read failed': '读取失败',
  'Invalid snapshot': '快照无效',
  'Stale · Read interrupted': '已失效 · 读取中断',
  'Stale · Read no longer verified': '已失效 · 读取证明已失效',
  'Stale · New snapshot unverified': '已失效 · 新快照未经核验',
  'Account values': '账户数据',
  '{currency} cash': '{currency} 现金余额',
  'Not provided': '未提供',
  'USD available': 'USD 可用资金',
  'USD reserved': 'USD 预留资金',
  'Instrument': '产品标识',
  'Quantity': '数量',
  '{quantity} shares': '{quantity} 股',
  'Booking batches': '入账批次',
  'Ledger status': '账本状态',
  'Accepted': '已受理',
  'Acknowledged': '已确认',
  'Partially filled': '部分成交',
  'Cancellation pending': '撤单待确认',
  'Filled': '全部成交',
  'Hold reason · {reason}': '暂挂原因 · {reason}',
  'None reported': '未报告',
  'FX time unknown · No combined valuation · SYNTH has no market assignment':
    '汇率时点未知 · 无合并估值 · SYNTH 未归属任何市场',
  'Market evidence': '市场证据',
  'Market': '市场',
  'Quote age': '行情时效',
  'Integration test': '集成测试',
  'Feature': '功能',
  'US stocks': '美股',
  'HK stocks': '港股',
  'US options': '美国期权',
  'HK options': '香港期权',
  'shares': '股',
  'contracts': '张',
  'Missing': '无行情',
  'Not run': '未运行',
  'Not connected': '未接入',
  'Disabled': '已禁用',
  'Unconnected sources': '未接入的数据源',
  'Broker link': '券商连接',
  'Risk usage': '风险额度使用情况',
  'Kill switch': '紧急停机开关',
  'Last reconciliation': '最近对账',
  'Order timeline': '订单时间线',
  'Authorization expiry': '授权到期时间',
  'Unknown': '未知',
  'Offline sample · v1.0.0 · Live trading and options disabled': '离线样例 · v1.0.0 · 实盘交易及期权已禁用',
  'Synthetic timing': '合成时序',
  'Future timestamp': '未来时点',
  'Expired': '已过期',
  'Within window': '有效期内',
  'Before expiry': '未到期',
} as const

export type Message = keyof typeof zh
export function translate(locale: Locale, key: Message) {
  return locale === 'en' ? key : zh[key]
}

// Both locales use Latin digits and a decimal point. Keep ungrouped ledger
// notation and the original fraction, including trailing zeros and signed zero.
export function decimal(locale: Locale, value: string) {
  const match = /^([+-]?)(\d+)(?:\.(\d+))?$/.exec(value)
  if (!match) throw new RangeError('Invalid decimal')
  const [, sign, whole, fraction] = match
  const format = new Intl.NumberFormat(locale, {useGrouping:false})
  return sign + format.format(BigInt(whole)) + (fraction === undefined ? '' : '.' + fraction)
}

export function utcTime(locale: Locale, millis: number) {
  if (!Number.isSafeInteger(millis) || Math.abs(millis) > 8640000000000000)
    return translate(locale, 'Unknown')
  return new Intl.DateTimeFormat(locale, {
    timeZone:'UTC', year:'numeric', month:'long', day:'numeric',
    hourCycle:'h23', hour:'2-digit', minute:'2-digit', second:'2-digit', fractionalSecondDigits:3,
  }).format(millis) + ' UTC'
}

export function languagePreference(storage: () => Pick<Storage,'getItem'|'setItem'>) {
  let locale: Locale = 'zh-CN'
  let unavailable = false
  try {
    if (storage().getItem(preferenceKey) === 'en') locale = 'en'
  } catch {
    unavailable = true
  }
  return {
    get locale() { return locale },
    get unavailable() { return unavailable },
    select(next: Locale) {
      if (next !== 'en' && next !== 'zh-CN') return
      locale = next
      try {
        const store = storage()
        store.setItem(preferenceKey, next)
        unavailable = store.getItem(preferenceKey) !== next
      } catch {
        unavailable = true
      }
    },
  }
}

export function pageLanguage(repaint: () => void) {
  const preference = languagePreference(() => window.localStorage)
  function sync() {
    document.documentElement.lang = preference.locale
    document.title = translate(preference.locale, 'QuantLab · Offline account sample')
  }
  sync()
  return {
    preference,
    select(next: Locale) {
      preference.select(next)
      sync()
      // Revalidate the current grant. Never cache or replay a Display here.
      repaint()
    },
  }
}
