#!/usr/bin/env bash
# Export from local objects only, without checking out or merging other branches.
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
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
base_day=9fc9eca367f5b06f982086f5938161e41866933a
day=8bd804699bb4184d8a61dd20b63a5e146ae22b27
night=f3ed8f5e001ed7ab4c3ab97d75a687a0f3c8553e
options=6814f885f5cfac12d0adfc5e0bc0fca88239b6e3
single=28ffeb4aa580d32bb0fe532e83c952843ede4899
multi=e65785ed5166e0096c21ab937ce7c43c7d3a4e68
record=ea7aa60b24e54a5eddcdbdd8921ba903a6cf3750
restore=33b6ce852fb382be9405d9de13259ce9cc2bfcc1
git merge-base --is-ancestor 1058af24555ac3f962bd6619cd6c08d5944865f5 HEAD
test "$(git rev-parse "$record^")" = "$multi"
test "$(git rev-parse "$restore~2")" = "$multi"
for source in "$record" "$restore"; do
  git diff --exit-code "$multi" "$source" -- backend/backtest/{micro,overnight}.py
done

export_comparison() {
  git archive "$record" backend/backtest/overnight_record.py | tar -xf - -C "$out/overnight"
  git archive "$restore" backend/backtest/{overnight_recovery,recovery}.py | tar -xf - -C "$out/overnight"
  (cd "$out" && sha256sum -c apps/web/report_hub/replay.sha256)
}

if [[ $profile == comparison ]]; then
  mkdir -- "$out"
  mkdir "$out/overnight"
  git archive HEAD apps/web/report_hub/{compare.sh,compare_regression.py,compare-cli.mjs,compare.mjs,replay_rows.py,replay.sha256} \
    | tar -xf - -C "$out"
  git archive "$multi" backend/backtest/{micro,overnight}.py | tar -xf - -C "$out/overnight"
  export_comparison
  exit 0
fi

git merge-base --is-ancestor b7de5345afebaf16a79d144ad0892381fb105117 HEAD
test "$(git rev-parse "$day~2")" = "$base_day"
test "$(git rev-parse "$single~2")" = e89ff3e4da7d7db9a1c48b30c4a6273395ebe3d8
events=52f1dfdad0a5259b0912bd160b4827dedf82fe11
half=6db8dc4164322bf9bffd27db0fcb74955782e7a2
test "$(git show -s --format=%P "$half")" = "$multi"
split=078e66c4c53c6dc08430f0f15983fb32e279d292
test "$(git show -s --format=%P "$split")" = "$multi"

if [[ $profile == costs ]]; then
  cost_view=69b92bd5026e4146134835a7e811859a563b837c
  cost_replay=23c7bc9d27cb255bd479aac274fb340b54f87f4e
  git merge-base --is-ancestor e4d6643cf7e4cd7f25cdd334c70f81c335fce005 HEAD
  test "$(git rev-parse "$cost_view~2")" = "$night"
  test "$(git rev-parse "$cost_replay^")" = "$multi"
fi

mkdir -- "$out"
mkdir -- "$out"/{backtest,overnight,option_replay}
git archive HEAD apps/web/report_hub | tar -xf - -C "$out"
mkdir "$out/half_day"
git archive "$half" backend/backtest/{half_day,micro,overnight}.py \
  backend/data/{market_quotes,outbox}.py contracts/market-v2/{examples,rules,snapshot.schema}.json \
  contracts/v1/{events.schema.json,examples/policy.json} | tar -xf - -C "$out/half_day"
mkdir "$out/split"
git archive "$split" backend/backtest/{split,micro,overnight}.py | tar -xf - -C "$out/split"
(cd "$out" && sha256sum -c apps/web/report_hub/sessions.sha256)
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$out"

# The Python packages have overlapping names and different implementations.
git archive "$day" apps/web/backtest/{app.jsx,generate.py,locale.mjs,messages.json,style.css,delisting.mjs} \
  | tar -xf - -C "$out/backtest"
git archive "$single" backend/backtest/{__main__,micro,recovery,delisting}.py \
  tests/backtest/test_delisting.py | tar -xf - -C "$out/backtest"
if [[ $profile == costs ]]; then
  git archive "$cost_view" apps/web/overnight/{app.jsx,generate.py,locale.mjs,messages.json,style.css,results.mjs,results.test.mjs,regression.py} \
    | tar -xf - -C "$out/overnight"
  git archive "$cost_replay" backend/backtest/{micro,overnight,overnight_costs}.py \
    tests/backtest/test_overnight_costs.py | tar -xf - -C "$out/overnight"
  (cd "$out" && sha256sum -c apps/web/report_hub/costs.sha256)
else
  git archive "$night" apps/web/overnight/{app.jsx,generate.py,locale.mjs,messages.json,style.css} \
    | tar -xf - -C "$out/overnight"
  git archive "$multi" backend/backtest/{micro,overnight}.py | tar -xf - -C "$out/overnight"
fi
# #42 and #46 use the same #40 ledger under both profiles.
export_comparison
# Keep the overnight generator's shared vocabulary at its original revision.
git archive "$base_day" apps/web/backtest/messages.json | tar -xf - -C "$out/overnight"
(cd "$out" && sha256sum -c apps/web/report_hub/day.sha256)
git archive "$options" apps/web/option_replay/{app.jsx,generate.py,history.mjs,locale.mjs,messages.json,style.css} \
  | tar -xf - -C "$out/option_replay"
git archive "$events" tools/option_replay/__main__.py backend/core/markets/{prefix,samples}.py \
  backend/data/outbox.py backend/oms/offline.py backend/options/{chain,market}.py \
  backend/options/lifecycle/{__init__,index}.py contracts/market-v2/{snapshot.schema,examples,rules}.json \
  contracts/v1/{events.schema.json,option-preview.schema.json,examples/policy.json} \
  contracts/simulator-handoff/history-index.json fixtures/synthetic/options/market.json \
  fixtures/synthetic/option-lifecycle/{US-C,US-P,HK-C,HK-P}.json | tar -xf - -C "$out/option_replay"
