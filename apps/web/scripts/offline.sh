#!/bin/sh
# Container entry only. Approval and the real check-kit.sh run are external.
set -eu
cd "$(dirname "$0")/.."
case "${1:-}" in
  build|unit|browser) phase=$1 ;;
  *) echo 'usage: sh scripts/offline.sh build|unit|browser' >&2; exit 2 ;;
esac
test "$#" = 1

# Guard against accidentally using the historical package files or a test receipt.
test "${WEB01_CHECK_EXIT:?missing check-kit.sh status}" = 0
grep -q '^MATERIAL_MATCH ' "${WEB01_CHECK_LOG:?missing check-kit.sh log}"
sha256sum -c - <<'SUMS'
62fe2e919044d2c96739f86a4476eb2b0cad8b793ee84d6786f3ecee7fc7fbd5  /check.sh
f89fa7e091c96bd33194a612892225cc99b7f12ea6ce4920087527b392050bfd  package.json
e67c3854eca668d16aeae4f30ababf38d1df2b550906bf673da068592e6e8560  package-lock.json
SUMS
. /check.sh
export TZ=UTC NODE_ENV=production npm_config_offline=true npm_config_ignore_scripts=true
export npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false
test "$(node -v)" = v24.15.0
test "$(npm -v)" = 11.16.0

step() {
  rc=0
  "$@" || rc=$?
  echo "$phase $* exit=$rc"
  return "$rc"
}
case "$phase" in
  build)
    step node node_modules/typescript/bin/tsc --noEmit
    step node scripts/vite-offline.mjs
    sha256sum index.html src/* tests/* scripts/* package*.json tsconfig.json \
      dist/vite/sample/* dist/vite/harness/* > dist/vite/SHA256SUMS
    ;;
  unit)
    step node --test tests/*.test.mjs
    mkdir -p dist
    # Node-only React markup fixture. Never used to produce the browser page.
    step node_modules/@esbuild/linux-x64/bin/esbuild tests/pages.jsx --platform=node \
      --packages=external --jsx=automatic --bundle --outfile=dist/pages.cjs
    step node dist/pages.cjs
    ;;
  browser)
    test -x "${CHROME_PATH:?missing fixed browser}"
    step sha256sum -c dist/vite/SHA256SUMS
    step node tests/browser.mjs status-vite
    ;;
esac
