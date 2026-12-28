# 股票回测离线报告

本页只读，展示两只合成股票的单日回放。美股 US-S 用 USD，港股 HK-S 用 HKD。没有汇率换算、跨市场合计或期权结果。打开报告不调用后端服务。它不会读取账户、发送订单或改变交易开关。

## 准备同版源码

此增量从 main 独立分出。依赖的草稿尚未全部合入。用本地已有的 Git 对象组装临时输入，保留各草稿原分支与合入顺序。先核本次获准的报告提交，再在该提交的仓库根目录用 Bash 导出。将 STAGE 指向隔离区内尚不存在的目录。缺对象或版本有变即停。

```bash
set -euo pipefail
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
base=3fa86ac0358066ab3b61eea4939479adf783054f
calc=e89ff3e4da7d7db9a1c48b30c4a6273395ebe3d8
git merge-base --is-ancestor "$base" "$calc"
mkdir "${STAGE:?choose a new staging path}"
git archive HEAD apps/web/backtest | tar -xf - -C "$STAGE"
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$STAGE"
git archive "$calc" backend/backtest | tar -xf - -C "$STAGE"
```

- #31 提供语言偏好、翻译、图标、样式与现有依赖锁。默认简体中文，切换时沿用 `quantlab.language`。浏览器按文件来源隔离存储，偏好不可写时显示提示，本页内切换仍可用。
- #36 含 #34 的股票回放、持有基准与金额格式化。生成器按买入后快照恢复，保留重复报价，逐点比对连续回放，不一致则停止生成。原始、提前修订、恰在截止和晚 1 ms 四组结果随本地 HTML 提供。页面只选取已生成的结果。金额与百分比按上游精度显示，UTC 保留毫秒。
- 对照 `backend/backtest/README.md` 的手算预期只在回归里使用。三点最大回撤仅观察初始、末根收盘和末次报价权益，不代表完整日内风险。半价差、滑点已计入成交价。

## 生成和查看

以下命令只用于本版获准、独立监护就绪的断网只读模拟容器。按原隔离流程将上述源码放入全新可写临时副本，以下从副本根目录执行。要求 SIMULATOR/A、LIVE_ENABLED=false、ALLOW_OPTIONS=false，固定 Python 3.12、Node 24.15.0、npm 11.16.0 和已核离线缓存。隔离脚本只读挂载到 `/check.sh`。WEB01_CHECK_LOG 与 WEB01_CHECK_EXIT 取本批管理员核验原始记录和退出码。脚本内检查不能替代批准或独立监护。每步保留输出和退出码，失败即停。

```sh
sh apps/web/backtest/offline.sh generate
```

产物在 `apps/web/dist/backtest/`，保留 index.html、app.css 和 app.js 同目录。仅在获准的隔离图形环境中，用固定浏览器及运行库打开该文件。无需本地服务器。

```sh
LD_LIBRARY_PATH="$CHROME_LIBS" "$CHROME_PATH" "file://$PWD/apps/web/dist/backtest/index.html"
```

## 针对性回归

```sh
sh apps/web/backtest/offline.sh unit
sh apps/web/backtest/offline.sh browser
```

单测先按 #31 的六列清单格式核翻译，再核默认文档、两币种逐笔成交、成本、净收益、基准、回撤、修订边界及缺市场。共享键由全局 `translate` 处理，报告新增英文键及简中译文集中在 `messages.json`。修改文案时同步独立预期 `messages.tsv`，核缺键、空译、占位符、混杂语言与本地字体覆盖。

浏览器阶段要求上面的生成结果和已核 CHROME_PATH、CHROME_LIBS。另生成 empty.html（未运行，不调用回放）、US-S.html 和 HK-S.html（仅含指定市场）。在 1280、360、320 像素下，四页均核中文默认、英文选择与刷新，再以英文正序、中文逆序切换四种情景。每步先核当前语言、完整正文与折叠明细，再展开核逐笔和基准。缺市场或未运行的卡片不得残留金额、时点或旧文案。已平仓的期末股数保留 0。

只接受报告本地资源，换语、展开、切情景不应新增请求。独立复核仍须比对同版计算输出与页面金额、双语和窄屏实帧。DOM 尺寸及页面请求记录无法证明实帧或全进程零外联尝试。
