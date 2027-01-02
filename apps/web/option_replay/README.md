# 美港期权事件回放

本页只读。合成样例 US-C、US-P 使用 USD，HK-C、HK-P 使用 HKD。四份历史独立起算，不跨合约或币种合计。时间为 UTC，保留毫秒。事件张数、余张、权利金乘数和每张交割股数分列。现金以本币分、交割以股展示变动前、增减和变动后。两份看跌合约的第 5 步冲回第 4 步，第 6 步为新指派。撤销只关联待确认事件。

## 准备同版输入

从本报告获准提交的仓库根目录，用本地已有对象导出到全新隔离目录。各草稿独立，未合入时也按以下版本取件。缺件或版本变化停步。

```bash
set -euo pipefail
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
stock=9fc9eca367f5b06f982086f5938161e41866933a
replay=52f1dfdad0a5259b0912bd160b4827dedf82fe11
mkdir "${STAGE:?choose a new staging path}"
git archive HEAD apps/web/option_replay | tar -xf - -C "$STAGE"
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$STAGE"
git archive "$stock" apps/web/backtest/{locale.mjs,messages.json,style.css} | tar -xf - -C "$STAGE"
git archive "$replay" tools/option_replay/__main__.py backend/core/markets/{prefix,samples}.py \
  backend/data/outbox.py backend/oms/offline.py backend/options/{chain,market}.py \
  backend/options/lifecycle/{__init__,index}.py contracts/market-v2/{snapshot.schema,examples,rules}.json \
  contracts/v1/{events.schema.json,option-preview.schema.json,examples/policy.json} \
  contracts/simulator-handoff/history-index.json fixtures/synthetic/options/market.json \
  fixtures/synthetic/option-lifecycle/{US-C,US-P,HK-C,HK-P}.json \
  tests/acceptance/simulator/markets/vega.tsv | tar -xf - -C "$STAGE"
```

- #31 提供偏好、全局词表、图标、样式和依赖锁。沿用 #37 的视觉、语言按钮及译文查询。默认简体中文，偏好键为 `quantlab.language`。本地文件的存储范围由浏览器决定。保存失败时提示，当前页面仍可换语。
- #38 的 `tools.option_replay.__main__.report()` 返回完整结果。生成器直接嵌入数据，页面不复算账务。原件缺步或上游拒绝时停止生成。页面加载和每次切换语言都复查四组结构、事件号及关联，缺步则隐藏全部结果。结构检查不能替代原件校验或金额对账。

## 生成、查看和回归

须另获期权版批准、管理员材料匹配和独立监护。股票批准不适用。仅在指定断网、只读根、非特权容器的全新临时副本根目录依次执行。固定 SIMULATOR/A、LIVE_ENABLED=false、ALLOW_OPTIONS=false。使用现有 Python 3.12、jsonschema、psycopg、时区数据、Node 24.15.0、npm 11.16.0 和已核离线缓存。/tmp 临时盘供 #38 建立一次性 SQLite 页游标。无需数据库服务或 HTTP 服务。

只读挂载上述 isolation.sh 到 /check.sh。OPTION_REPLAY_CHECK_LOG 和 OPTION_REPLAY_CHECK_EXIT 由监护方提供本批原始核验日志路径及退出码。脚本内检查不签发授权。各段保留输出和退出码，任一失败即停。

```sh
sh apps/web/option_replay/offline.sh generate
sh apps/web/option_replay/offline.sh unit
sh apps/web/option_replay/offline.sh browser
```

浏览器段需获准的 CHROME_PATH、CHROME_LIBS、字体和运行库。查看时保持 index.html、app.css 和 app.js 同目录，在获准的隔离图形环境打开本地文件。

```sh
LD_LIBRARY_PATH="$CHROME_LIBS" "$CHROME_PATH" "file://$PWD/apps/web/dist/option_replay/index.html"
```

单测对照 QA-02 的 vega.tsv 和固定合约条款，逐行核 26 步，逐步删行与重复，另核六列词表、错币种、错交割单位、错冲回和缺金额。浏览器在 1280、360、320 像素逐行核双语显示，复核英语偏好刷新。在完整页面的内存数据中分别移除 HK-P/5、US-C/1，逐次换语及切回均须无旧行、金额或导航。页面请求检查不证明进程树零外联或实帧时限。

仅限合成事件展示，不读写交易账、不连接券商，不作为策略回测或交易验收。回退时停用本报告产物，以反向提交撤回本目录。
