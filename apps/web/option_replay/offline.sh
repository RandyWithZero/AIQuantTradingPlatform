#!/bin/sh
# For an already approved, independently supervised offline copy only.
set -eu
cd "$(dirname "$0")/../../.."
test "$#" = 1
test "${OPTION_REPLAY_CHECK_EXIT:?missing check-kit.sh status}" = 0
grep -q '^MATERIAL_MATCH ' "${OPTION_REPLAY_CHECK_LOG:?missing check-kit.sh log}"
sha256sum -c - <<'SUMS'
62fe2e919044d2c96739f86a4476eb2b0cad8b793ee84d6786f3ecee7fc7fbd5  /check.sh
f89fa7e091c96bd33194a612892225cc99b7f12ea6ce4920087527b392050bfd  apps/web/package.json
e67c3854eca668d16aeae4f30ababf38d1df2b550906bf673da068592e6e8560  apps/web/package-lock.json
35ad2e21a8d025e51146010e347619b35f09e6894b35ab2c86df93befec8399b  tools/option_replay/__main__.py
a1b417b0ab4ec8b34d40a02fc0b16a39df856c4bc065424bdfa26f8e8ec6b864  tests/acceptance/simulator/markets/vega.tsv
SUMS
. /check.sh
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
      mkdir dist/option_replay
      npm ci --offline --ignore-scripts --include=dev --include=optional --no-audit --no-fund
      node_modules/@esbuild/linux-x64/bin/esbuild option_replay/app.jsx --bundle --jsx=automatic \
        --minify --target=es2022 --outfile=dist/option_replay/app.js
    )
    python -B -m apps.web.option_replay.generate
    ;;
  unit)
    node --test apps/web/option_replay/report.test.mjs
    ;;
  browser)
    test -x "${CHROME_PATH:?missing fixed browser}"
    test -s apps/web/dist/option_replay/index.html
    node apps/web/option_replay/browser.mjs
    ;;
  *) echo 'usage: sh apps/web/option_replay/offline.sh generate|unit|browser' >&2; exit 2 ;;
esac
