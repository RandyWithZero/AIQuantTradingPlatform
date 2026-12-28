#!/usr/bin/env bash
# Export from local objects only, without checking out or merging other branches.
set -euo pipefail
cd "$(dirname "$0")/../../.."
out=${1:?new staging directory required}
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
day=9fc9eca367f5b06f982086f5938161e41866933a
night=f3ed8f5e001ed7ab4c3ab97d75a687a0f3c8553e
options=6814f885f5cfac12d0adfc5e0bc0fca88239b6e3
single=e89ff3e4da7d7db9a1c48b30c4a6273395ebe3d8
multi=e65785ed5166e0096c21ab937ce7c43c7d3a4e68
events=52f1dfdad0a5259b0912bd160b4827dedf82fe11

mkdir -- "$out"
mkdir -- "$out"/{backtest,overnight,option_replay}
git archive HEAD apps/web/report_hub | tar -xf - -C "$out"
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$out"

# The Python packages have overlapping names and different implementations.
git archive "$day" apps/web/backtest/{app.jsx,generate.py,locale.mjs,messages.json,style.css} \
  | tar -xf - -C "$out/backtest"
git archive "$single" backend/backtest/{__main__,micro,recovery}.py | tar -xf - -C "$out/backtest"
git archive "$night" apps/web/overnight/{app.jsx,generate.py,locale.mjs,messages.json,style.css} \
  | tar -xf - -C "$out/overnight"
git archive "$day" apps/web/backtest/messages.json | tar -xf - -C "$out/overnight"
git archive "$multi" backend/backtest/{micro,overnight}.py | tar -xf - -C "$out/overnight"
git archive "$options" apps/web/option_replay/{app.jsx,generate.py,history.mjs,locale.mjs,messages.json,style.css} \
  | tar -xf - -C "$out/option_replay"
git archive "$events" tools/option_replay/__main__.py backend/core/markets/{prefix,samples}.py \
  backend/data/outbox.py backend/oms/offline.py backend/options/{chain,market}.py \
  backend/options/lifecycle/{__init__,index}.py contracts/market-v2/{snapshot.schema,examples,rules}.json \
  contracts/v1/{events.schema.json,option-preview.schema.json,examples/policy.json} \
  contracts/simulator-handoff/history-index.json fixtures/synthetic/options/market.json \
  fixtures/synthetic/option-lifecycle/{US-C,US-P,HK-C,HK-P}.json | tar -xf - -C "$out/option_replay"
