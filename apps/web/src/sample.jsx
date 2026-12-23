import {flushSync} from 'react-dom'
import {createRoot} from 'react-dom/client'
import {Status} from './Status.tsx'
import {accountPage, bindPage} from './page.ts'

const root = createRoot(document.getElementById('app'))
const page = accountPage(state => {
  flushSync(() => root.render(<Status state={state}/>))
})
bindPage(page, window, document)
