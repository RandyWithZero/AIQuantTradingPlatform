// Build classic scripts so the two pages can run from file: under the original CSP.
import assert from 'node:assert/strict'
import {copyFileSync, mkdirSync, readFileSync, writeFileSync} from 'node:fs'
import {resolve} from 'node:path'
import {build, version} from 'vite'

assert.equal(version, '7.3.8')
const template = readFileSync('index.html', 'utf8')
assert.ok(template.includes("connect-src 'none'"))
assert.ok(template.includes('<script defer src="dist/sample.js"></script>'))
assert.ok(template.includes('href="src/status.css"'))

async function bundle(name, entry) {
  const result = await build({
    configFile: false, envDir: false, publicDir: false,
    mode: 'production',
    define: {'process.env.NODE_ENV': '"production"'},
    esbuild: {jsx: 'automatic'},
    build: {
      write: false,
      target: 'es2022',
      lib: {entry: resolve(entry), name: 'OfflinePage', formats: ['iife'], fileName: () => name+'.js'},
    },
  })
  const outputs = (Array.isArray(result) ? result : [result]).flatMap(item => item.output)
  assert.equal(outputs.length, 1)
  const [chunk] = outputs
  assert.equal(chunk.type, 'chunk')
  assert.equal(chunk.facadeModuleId, resolve(entry))
  assert.deepEqual([...chunk.imports, ...chunk.dynamicImports], [])
  const modules = Object.keys(chunk.modules)
  assert.ok(modules.includes(resolve('src/Status.tsx')))
  if (name === 'sample') {
    assert.ok(modules.includes(resolve('src/page.ts')))
    assert.ok(!modules.some(id => id.includes('/tests/')))
    assert.doesNotMatch(chunk.code, /window\.observe|synthetic-viewer|960\.00/)
  } else {
    assert.ok(modules.includes(resolve('tests/recovery-fixture.mjs')))
  }
  const folder = 'dist/vite/'+name
  mkdirSync(folder)
  const html = template.replace('dist/sample.js', name+'.js').replace('src/status.css', 'status.css')
  writeFileSync(folder+'/index.html', html)
  copyFileSync('src/status.css', folder+'/status.css')
  writeFileSync(folder+'/'+name+'.js', chunk.code)
  console.log('Vite', version, entry, '->', folder, modules.length, 'modules')
}

mkdirSync('dist', {recursive: true})
mkdirSync('dist/vite') // Refuse a stale or partial build.
await bundle('sample', 'src/sample.jsx')
await bundle('harness', 'tests/harness.jsx')
