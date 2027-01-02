#!/usr/bin/env bash
# All profiles read only the pinned files from this source tree.
set -euo pipefail
cd "$(dirname "$0")/../../.."
profile=classic
if [[ ${1:-} == --costs ]]; then
  profile=costs
  shift
elif [[ ${1:-} == --comparison-only ]]; then
  profile=comparison
  shift
fi
test "$#" = 1
out=${1:?new staging directory required}
python -I -B -S apps/web/report_hub/stage.py "$profile" "$out"
(cd "$out/apps/web/report_hub" && sha256sum -c replay.sha256)
if [[ $profile != comparison ]]; then
  (cd "$out" && sha256sum -c apps/web/report_hub/{day,sessions,replay}.sha256)
fi
if [[ $profile == costs ]]; then
  (cd "$out" && sha256sum -c apps/web/report_hub/costs.sha256)
fi
