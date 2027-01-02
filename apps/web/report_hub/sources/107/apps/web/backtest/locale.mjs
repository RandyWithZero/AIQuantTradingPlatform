import {translate, zh} from '../src/locale.ts'
import reportZh from './messages.json' with {type:'json'}

// Match the global English-key convention without mutating the shared dictionary.
export const languageNames = {'zh-CN':'简体中文', en:'English'}

export function reportText(locale, key) {
  if (Object.hasOwn(zh, key)) return translate(locale, key)
  if (!Object.hasOwn(reportZh, key) || !reportZh[key].trim())
    throw new RangeError('Missing report translation: ' + key)
  return locale === 'en' ? key : reportZh[key]
}
