#!/usr/bin/env bash
# Standalone comparison in the approved export. No HTML, npm or browser.
set -euo pipefail
cd "$(dirname "$0")/../../.."
if (( $# )) && [[ $# != 1 || $1 != --regression ]]; then
  echo "usage: compare.sh [--regression]" >&2
  exit 2
fi
sha256sum --quiet -c apps/web/report_hub/replay.sha256
if (( $# )); then
  exec python -I -B apps/web/report_hub/compare_regression.py
fi
python -I -B apps/web/report_hub/replay_rows.py | node apps/web/report_hub/compare-cli.mjs
