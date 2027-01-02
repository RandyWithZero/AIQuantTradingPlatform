import {mountReadOnly} from './entry.js'
import {flushSync} from 'react-dom'
import {createRoot} from 'react-dom/client'
import {Status} from './Status.tsx'

// The sample passes no inputs. Only the separate test bundle supplies a host.
export function mountStatus(authorities,proof,host,committed) {
  return mountReadOnly((node,language) => {
    const root = createRoot(node)
    const peer = node.id==='app-peer'
    return (state,beforeNavigate,origin) => {
      flushSync(() => root.render(<Status state={state} language={language}
        beforeNavigate={beforeNavigate} prefix={peer?'peer-':''}/>))
      committed?.(peer?'B':'A',state,origin)
    }
  },authorities,proof,host)
}
