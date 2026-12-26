import {pageLanguage} from './locale.ts'
import {flushSync} from 'react-dom'
import {createRoot} from 'react-dom/client'
import {Status} from './Status.tsx'
import {accountPage, bindPage} from './page.ts'

const root = createRoot(document.getElementById('app'))
const language = pageLanguage(() => page.repaint())
const page = accountPage((state, beforeNavigate) => {
  flushSync(() => root.render(<Status state={state} language={language} beforeNavigate={beforeNavigate}/>))
})
bindPage(page, window, document)
