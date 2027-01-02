import {mountStatus} from './mount.jsx'

// The offline host has neither a read verifier nor independent synchronous
// coverage. Keep both absent. A DOM node or another tab cannot provide them.
mountStatus()
