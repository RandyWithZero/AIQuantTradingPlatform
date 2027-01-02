#!/bin/sh
# For an already approved, independently supervised offline copy only.
set -eu
cd "$(dirname "$0")/../../.."
test "$#" = 1
test "${OVERNIGHT_COSTS_CHECK_EXIT:?missing check-kit.sh status}" = 0
grep -q '^MATERIAL_MATCH ' "${OVERNIGHT_COSTS_CHECK_LOG:?missing check-kit.sh log}"
sha256sum -c - <<'SUMS'
62fe2e919044d2c96739f86a4476eb2b0cad8b793ee84d6786f3ecee7fc7fbd5  /check.sh
f89fa7e091c96bd33194a612892225cc99b7f12ea6ce4920087527b392050bfd  apps/web/package.json
e67c3854eca668d16aeae4f30ababf38d1df2b550906bf673da068592e6e8560  apps/web/package-lock.json
06df83a7aa7f4d1f9fa6119b70973e2e264ad415fd8a4f9b82f6543a93e62201  backend/backtest/overnight.py
41303ce4e7e19024a1a83ba10196cbd8fe61b7fd6105ab669bd40e2b9d8fd639  backend/backtest/micro.py
cd7eaae5799b143091a499513ff4fddeb2fe6482ec31e6d30d122f318d4b3bec  backend/backtest/overnight_costs.py
SUMS
. /check.sh
unset PYTHONPATH NODE_PATH
export TZ=UTC npm_config_offline=true npm_config_ignore_scripts=true
export npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false
test "$(node -v)" = v24.15.0
test "$(npm -v)" = 11.16.0

case "$1" in
  generate)
    (
      cd apps/web
      test ! -e node_modules
      mkdir -p dist
      mkdir dist/overnight
      npm ci --offline --ignore-scripts --include=dev --include=optional --no-audit --no-fund
      node_modules/@esbuild/linux-x64/bin/esbuild overnight/app.jsx --bundle --jsx=automatic \
        --minify --target=es2022 --outfile=dist/overnight/app.js
    )
    python -B -m apps.web.overnight.generate
    ;;
  unit)
    node --test apps/web/overnight/locale.test.mjs apps/web/overnight/results.test.mjs
    python -B -m unittest -v apps.web.overnight.regression
    ;;
  browser)
    test -x "${CHROME_PATH:?missing fixed browser}"
    test -s apps/web/dist/overnight/index.html
    node apps/web/overnight/browser.mjs
    ;;
  *) echo 'usage: sh apps/web/overnight/offline.sh generate|unit|browser' >&2; exit 2 ;;
esac
