import {reportText} from '../backtest/locale.mjs'
import zh from './messages.json' with {type:'json'}

export function overnightText(locale, key) {
  if (!Object.hasOwn(zh,key)) return reportText(locale,key)
  if (!zh[key].trim()) throw new RangeError('Empty translation: '+key)
  return locale === 'en' ? key : zh[key]
}
