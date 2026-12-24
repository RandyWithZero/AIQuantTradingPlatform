import {mountReadOnly} from './entry.js'
import {flushSync} from 'react-dom'
import {createRoot} from 'react-dom/client'
import {Status} from './Status.tsx'

// The offline host has neither a read verifier nor independent synchronous
// coverage. Keep both absent. A DOM node or another tab cannot provide them.
mountReadOnly((node,language) => {
  const root = createRoot(node)
  return (state, beforeNavigate) => {
    flushSync(() => root.render(<Status state={state} language={language} beforeNavigate={beforeNavigate}/>))
  }
})
