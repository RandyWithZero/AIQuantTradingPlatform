#!/usr/bin/env bash
# Standalone comparison in the approved export. No HTML, npm or browser.
set -euo pipefail
cd "$(dirname "$0")"
sha256sum --quiet -c replay.sha256
if (( $# == 0 )); then
  python -I -B -S replay_rows.py | node compare-cli.mjs
elif [[ $# == 1 && $1 == --regression ]]; then
  exec python -I -B -S compare_regression.py
elif [[ $1 == --summary && $# -le 2 && ${2-zh} =~ ^(zh|en)$ ]]; then
  exec python -I -B -S summary.py "${2-zh}"
else
  echo "usage: compare.sh [--summary [zh|en] | --regression]" >&2
  exit 2
fi
