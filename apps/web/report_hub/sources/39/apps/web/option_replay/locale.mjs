import {reportText} from '../backtest/locale.mjs'
import zh from './messages.json' with {type:'json'}

export function optionText(locale, key) {
  if (!Object.hasOwn(zh, key)) return reportText(locale, key)
  if (!zh[key].trim()) throw new RangeError('Empty translation: '+key)
  return locale === 'en' ? key : zh[key]
}

export const events = {
  POSITION:'Open position', PENDING:'Pending confirmation', CANCEL:'Cancel pending',
  EXERCISE:'Exercise', ASSIGNMENT:'Assignment', REVERSE:'Reversal',
  OBSERVE:'Observation', EXPIRY:'Expiry', LAPSE:'Lapse',
}
