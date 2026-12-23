import {pageLanguage} from './locale.ts'
import {flushSync} from 'react-dom'
import {createRoot} from 'react-dom/client'
import {Status} from './Status.tsx'
import {accountPage, bindPage} from './page.ts'

const root = createRoot(document.getElementById('app'))
const language = pageLanguage(() => page.repaint())
const page = accountPage(state => {
  flushSync(() => root.render(<Status state={state} language={language}/>))
})
bindPage(page, window, document)
