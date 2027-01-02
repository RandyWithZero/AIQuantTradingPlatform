#!/usr/bin/env bash
# Export only the local Git objects pinned for this report.
set -euo pipefail
cd "$(dirname "$0")/../../.."
out=${1:?new staging directory required}
base=f3ed8f5e001ed7ab4c3ab97d75a687a0f3c8553e
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
stock=9fc9eca367f5b06f982086f5938161e41866933a
replay=e65785ed5166e0096c21ab937ce7c43c7d3a4e68
costs=23c7bc9d27cb255bd479aac274fb340b54f87f4e
git merge-base --is-ancestor "$base" HEAD
test "$(git rev-parse "$costs^")" = "$replay"
mkdir -- "$out"
git archive HEAD apps/web/overnight | tar -xf - -C "$out"
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$out"
git archive "$stock" apps/web/backtest/{locale.mjs,messages.json,style.css} | tar -xf - -C "$out"
git archive "$costs" backend/backtest/{micro,overnight,overnight_costs}.py \
  tests/backtest/test_overnight_costs.py | tar -xf - -C "$out"
