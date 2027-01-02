# 股票回测离线报告

本页只读，展示两只合成股票的单日回放。美股 US-S 用 USD，港股 HK-S 用 HKD。没有汇率换算、跨市场合计或期权结果。打开报告不调用后端服务。它不会读取账户、发送订单或改变交易开关。

## 准备同版源码

此增量基于 #37。用本地已有的 Git 对象组装临时输入，保留各草稿原分支与合入顺序。先核本次获准的报告提交，再在该提交的仓库根目录用 Bash 导出。将 STAGE 指向隔离区内尚不存在的目录。缺对象或版本有变即停。

```bash
set -euo pipefail
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
base=3fa86ac0358066ab3b61eea4939479adf783054f
recovery=e89ff3e4da7d7db9a1c48b30c4a6273395ebe3d8
calc=28ffeb4aa580d32bb0fe532e83c952843ede4899
git merge-base --is-ancestor 9fc9eca367f5b06f982086f5938161e41866933a HEAD
git merge-base --is-ancestor "$base" "$recovery"
git merge-base --is-ancestor "$recovery" "$calc"
mkdir "${STAGE:?choose a new staging path}"
git archive HEAD apps/web/backtest | tar -xf - -C "$STAGE"
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$STAGE"
git archive "$calc" backend/backtest tests/backtest/test_delisting.py | tar -xf - -C "$STAGE"
```

- #31 提供语言偏好、翻译、图标、样式与现有依赖锁。默认简体中文，切换时沿用 `quantlab.language`。浏览器按文件来源隔离存储，偏好不可写时显示提示，本页内切换仍可用。
- #36 含 #34 的股票回放、持有基准与金额格式化。生成器按买入后快照恢复，保留重复报价，逐点比对连续回放，不一致则停止生成。原始、提前修订、恰在截止和晚 1 ms 四组结果随本地 HTML 提供。页面只选取已生成的结果。金额与百分比按上游精度显示，UTC 保留毫秒。
- 对照 `backend/backtest/README.md` 的手算预期只在回归里使用。三点最大回撤仅观察初始、末根收盘和末次报价权益，不代表完整日内风险。半价差、滑点已计入成交价。

## 退市情景

选择“已确认结算”或“缺结算依据”。两市各按策略、买入持有两栏显示。生成器直接取 #106 的 `delisting.market(route)`，逐账比对连续与买入后恢复输出，差异即停。页面只展示回放投影。页脚摘要标识原始基础样例，退市事件由上面固定的计算版本提供。

保留前三点，第四点 U4 或 H4 退市，结束回放。结算款只到账一次，无卖出、追加成交或手续费，后续报价不参与估值。退市三点回撤取初始、买入后、退市权益。缺依据时保留买后现金、手续费和待核股数，每股结算价、到账、期末权益、净收益、回撤和两账收益差额均显示 NA。

下表为两账各自的手算对照，初始各为本币 10000.00，买入手续费各 1.00。港股每股 HKD 8.00 是 Alpha 为本例独立选取的合成假设，与美股价格无换算关系。

|市场|买后现金|确认到账|确认后权益|净收益|两账差额|缺依据待核股数|
|---|---:|---:|---:|---:|---:|---:|
|US-S / USD|8988.80|10 × 80.00|9788.80|−211.20|0.00|10|
|HK-S / HKD|8989.00|100 × 8.00|9789.00|−211.00|0.00|100|

## 生成和查看

以下命令只用于本版获准、独立监护就绪的断网只读模拟容器。按原隔离流程将上述源码放入全新可写临时副本，以下从副本根目录执行。要求 SIMULATOR/A、LIVE_ENABLED=false、ALLOW_OPTIONS=false，固定 Python 3.12、Node 24.15.0、npm 11.16.0 和已核离线缓存。隔离脚本只读挂载到 `/check.sh`。WEB01_CHECK_LOG 与 WEB01_CHECK_EXIT 取本批管理员核验原始记录和退出码。脚本内检查不能替代批准或独立监护。每步保留输出和退出码，失败即停。

先用锁定的 pytest 核回放。页面还需本版材料匹配，再顺序生成、核对文档与查看。

```sh
set -eu
python -B -m backend.backtest.delisting
python -B -m pytest -q -p no:cacheprovider tests/backtest/test_delisting.py
sh apps/web/backtest/offline.sh generate
```

产物在 `apps/web/dist/backtest/`，保留 index.html、app.css 和 app.js 同目录。仅在获准的隔离图形环境中，用固定浏览器及运行库打开该文件。无需本地服务器。

```sh
LD_LIBRARY_PATH="$CHROME_LIBS" "$CHROME_PATH" "file://$PWD/apps/web/dist/backtest/index.html"
```

## 针对性回归

```sh
set -eu
sh apps/web/backtest/offline.sh unit
sh apps/web/backtest/offline.sh browser
```

单测需要上一步的 index.html。按 #31 的六列清单格式核翻译，并核默认文档、两币种逐笔成交、成本、净收益、基准、回撤、修订边界及缺市场。共享键由全局 `translate` 处理，报告新增英文键及简中译文集中在 `messages.json`。修改文案时同步独立预期 `messages.tsv`，核缺键、空译、占位符与混杂语言。本地字体覆盖还需单独核验。

退市专项逐点比对两条回放路径和生成值，另核真零与 NA 互换、错市场及缺账拒显。浏览器在原四档之外双向切换两种退市状态，再返回原始行情。双市场页另逐市移除待核持有账或整个市场，分别切情景或换语，检查当次撤下该市场明细、对市保留，恢复原段后再核双市。

首显校验以原行情连续回放中各账的前三点为参照，逐点核事件、UTC、现金、股数、累计费和权益。已结算时用本币整数分核期末权益减期初权益、策略减持有净收益及到账额。页面只显示回放原值，矛盾时撤下该市场两栏。同一文档内的交叉核对无法证明整份文档的来源，仍须独立核对同版输入和产物。

浏览器专项在全新临时目录 `apps/web/dist/backtest-cases/` 复制同版 JS、CSS，另写 8 份仅供反例使用的 HTML。美港各两栏分别只把已结算净收益或待核第三点权益改成 `0.00`，再从原始行情首选该情景、换语、切到另一合法情景、切回、换回中文并返回原始行情。每步检查两市，合法情景保留真零差额或 NA。反例目录随临时副本回收，不用于查看或交付。

浏览器阶段要求上面的生成结果和已核 CHROME_PATH、CHROME_LIBS。另生成 empty.html（未运行，不调用回放）、US-S.html 和 HK-S.html（仅含指定市场）。在 1280、360、320 像素下，四页均核中文默认、英文选择与刷新，再以英文正序、中文逆序切换四种情景。每步先核当前语言、完整正文与折叠明细，再展开核逐笔和基准。缺市场或未运行的卡片不得残留金额、时点或旧文案。已平仓的期末股数保留 0。

只接受报告本地资源，换语、展开、切情景不应新增请求。独立复核仍须比对同版计算输出与页面金额、双语和窄屏实帧。DOM 尺寸及页面请求记录无法证明实帧或全进程零外联尝试。
