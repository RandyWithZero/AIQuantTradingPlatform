#!/bin/sh
# Only inside a separately approved and independently supervised offline copy.
set -eu
cd "$(dirname "$0")/../../.."
export HUB_PROFILE=classic
if [ "${1:-}" = --costs ]; then
  shift
  export HUB_PROFILE=costs
  test "${COST_HUB_CHECK_EXIT:?missing cost hub check status}" = 0
  grep -q '^MATERIAL_MATCH ' "${COST_HUB_CHECK_LOG:?missing cost hub check log}"
  sha256sum -c apps/web/report_hub/costs.sha256
else
  test "${HUB_CHECK_EXIT:?missing material check status}" = 0
  grep -q '^MATERIAL_MATCH ' "${HUB_CHECK_LOG:?missing material check log}"
  sha256sum -c - <<'CLASSIC'
864ff39afe8dab8a928a92a494cc955ac458462e0f7151775e5ea8e9d2d6c4c1  overnight/apps/web/overnight/generate.py
CLASSIC
fi
sha256sum -c apps/web/report_hub/sessions.sha256
sha256sum -c - <<'SUMS'
62fe2e919044d2c96739f86a4476eb2b0cad8b793ee84d6786f3ecee7fc7fbd5  /check.sh
f89fa7e091c96bd33194a612892225cc99b7f12ea6ce4920087527b392050bfd  apps/web/package.json
e67c3854eca668d16aeae4f30ababf38d1df2b550906bf673da068592e6e8560  apps/web/package-lock.json
83d2b03d89c9fe24ea040120a74a5da32696190b30c9ca9184a57a7324fedcfa  backtest/apps/web/backtest/generate.py
468bdfda3cab499e2748f99138eb2df473b16fe76876d52af432b1795899b2e6  option_replay/apps/web/option_replay/generate.py
9605c9d5882a86391aa7ef83462dac033d3d6c015432f84a53398f6d3392fcb4  backtest/backend/backtest/micro.py
41303ce4e7e19024a1a83ba10196cbd8fe61b7fd6105ab669bd40e2b9d8fd639  overnight/backend/backtest/micro.py
06df83a7aa7f4d1f9fa6119b70973e2e264ad415fd8a4f9b82f6543a93e62201  overnight/backend/backtest/overnight.py
35ad2e21a8d025e51146010e347619b35f09e6894b35ab2c86df93befec8399b  option_replay/tools/option_replay/__main__.py
SUMS
. /check.sh
unset PYTHONPATH NODE_PATH
export TZ=UTC npm_config_offline=true npm_config_ignore_scripts=true
export npm_config_update_notifier=false npm_config_fund=false npm_config_audit=false
test "$(node -v)" = v24.15.0
test "$(npm -v)" = 11.16.0
action=${1:?generate, unit or browser required}
shift
case "$action" in
  generate)
    test ! -e apps/web/node_modules
    mkdir apps/web/dist
    python -B -m apps.web.report_hub.assemble "$@"
    cd apps/web
    npm ci --offline --ignore-scripts --include=dev --include=optional --no-audit --no-fund
    node_modules/@esbuild/linux-x64/bin/esbuild report_hub/app.jsx --bundle --jsx=automatic \
      --target=chrome149 --minify --outfile=dist/app.js
    test -s dist/app.css && test -s dist/app.js || exit 1
    mv dist/index.pending dist/index.html
    ;;
  unit)
    test "$#" = 0
    if [ "$HUB_PROFILE" = costs ]; then
      (cd overnight && python -B -m unittest -v apps.web.overnight.regression)
      node --test overnight/apps/web/overnight/results.test.mjs
    fi
    python -B -m unittest -v apps.web.report_hub.regression
    (cd half_day && python -I -B ../apps/web/report_hub/session_test.py)
    (cd split && python -I -B ../apps/web/report_hub/session_test.py)
    ;;
  browser)
    test "$#" = 0
    test -x "${CHROME_PATH:?missing fixed browser}"
    test -s apps/web/dist/index.html
    python -B -m apps.web.report_hub.regression
    node apps/web/report_hub/browser.mjs
    ;;
  *) exit 2 ;;
esac
