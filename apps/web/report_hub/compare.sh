#!/usr/bin/env bash
# Standalone comparison in the approved export. No HTML, npm or browser.
set -euo pipefail
cd "$(dirname "$0")/../../.."
sha256sum --quiet -c apps/web/report_hub/replay.sha256
python -I -B apps/web/report_hub/replay_rows.py | node apps/web/report_hub/compare-cli.mjs
