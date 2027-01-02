#!/bin/sh
# For an already approved, independently supervised offline copy only.
set -eu
cd "$(dirname "$0")/../../.."
test "$#" = 1
test "${WEB01_CHECK_EXIT:?missing check-kit.sh status}" = 0
grep -q '^MATERIAL_MATCH ' "${WEB01_CHECK_LOG:?missing check-kit.sh log}"
sha256sum -c - <<'SUMS'
62fe2e919044d2c96739f86a4476eb2b0cad8b793ee84d6786f3ecee7fc7fbd5  /check.sh
f89fa7e091c96bd33194a612892225cc99b7f12ea6ce4920087527b392050bfd  apps/web/package.json
e67c3854eca668d16aeae4f30ababf38d1df2b550906bf673da068592e6e8560  apps/web/package-lock.json
ac6f41043616fce4ec5e21b919b12850879714a3104e3eab2447587d521088c8  backend/backtest/__main__.py
9605c9d5882a86391aa7ef83462dac033d3d6c015432f84a53398f6d3392fcb4  backend/backtest/micro.py
611b73cc74ade2edf5310e23f8634dd9e873615a67a1ceb7d2b60530a30413f2  backend/backtest/recovery.py
b39652d1503da01d5ff91fe1e267e4c3b6344be3921f36947bdd68aafb453aa3  backend/backtest/delisting.py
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
      mkdir dist/backtest
      npm ci --offline --ignore-scripts --include=dev --include=optional --no-audit --no-fund
      node_modules/@esbuild/linux-x64/bin/esbuild backtest/app.jsx --bundle --jsx=automatic \
        --minify --target=es2022 --outfile=dist/backtest/app.js
    )
    python -B -m apps.web.backtest.generate
    ;;
  unit)
    node --test apps/web/backtest/locale.test.mjs apps/web/backtest/delisting.test.mjs
    python -B -m unittest -v apps.web.backtest.regression
    ;;
  browser)
    test -x "${CHROME_PATH:?missing fixed browser}"
    test -s apps/web/dist/backtest/index.html
    python -B -m apps.web.backtest.generate --empty
    python -B -m apps.web.backtest.generate --market US-S
    python -B -m apps.web.backtest.generate --market HK-S
    node apps/web/backtest/browser.mjs
    ;;
  *) echo 'usage: sh apps/web/backtest/offline.sh generate|unit|browser' >&2; exit 2 ;;
esac
