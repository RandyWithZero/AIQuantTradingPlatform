import {pageLanguage} from './locale.ts'
import {flushSync} from 'react-dom'
import {createRoot} from 'react-dom/client'
import {Status} from './Status.tsx'
import {accountPair, bindPage} from './page.ts'

// The offline host has neither a read verifier nor independent synchronous
// coverage. Keep both absent. A DOM node or another tab cannot provide them.
const mounts = {A:document.getElementById('app'), B:document.getElementById('app-peer')}
const pair = accountPair(mounts)
const pages = []
const language = pageLanguage(() => pages.forEach(page => page.repaint()))
for (const [name,node] of Object.entries(mounts)) {
  if (!node) continue
  const root = createRoot(node)
  const page = pair[name]((state, beforeNavigate) => {
    flushSync(() => root.render(<Status state={state} language={language} beforeNavigate={beforeNavigate}/>))
  })
  pages.push(page)
  bindPage(page, window, document)
}
