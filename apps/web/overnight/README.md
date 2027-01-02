# 跨日股票回测

每个市场一只合成股票，US-S 用 USD，HK-S 用 HKD，互不合计。默认简体中文，支持英语切换，沿用 #37 的样式和词表机制及 #31 的 `quantlab.language` 偏好。浏览器可能隔离不同本地文件的存储，无法保存时显示提示。

选择「正常行情」或「缺开盘价」对照策略和买入持有。每列按 UTC 展示 3 月 6 日和 3 月 9 日的九个估值截止时点，费用为累计值，权益已扣费。缺开盘价时第 5 点权益、全程最大回撤与峰谷时间均为 NA，表示缺数据。保留该点累计费用和后续有效估值，仍可按末值显示净收益。

## 准备

从本报告获准提交的仓库根目录用 Bash 导出到新目录。只读复用固定版本，保留原分支和各自绑定。缺件、漂移或任一步失败即停。

```bash
set -euo pipefail
ui=ed696ebc24f5375bf3dba7aaae545bbe3ddf6a55
stock=9fc9eca367f5b06f982086f5938161e41866933a
calc=e65785ed5166e0096c21ab937ce7c43c7d3a4e68
mkdir "${STAGE:?choose a new staging path}"
git archive HEAD apps/web/overnight | tar -xf - -C "$STAGE"
git archive "$ui" apps/web/src/{locale.ts,Navigation.tsx,status.css} \
  apps/web/{package.json,package-lock.json} ops/simulator/isolation.sh | tar -xf - -C "$STAGE"
git archive "$stock" apps/web/backtest/{locale.mjs,messages.json,style.css} | tar -xf - -C "$STAGE"
git archive "$calc" backend/backtest/{micro,overnight}.py | tar -xf - -C "$STAGE"
```

## 生成与查看

须有本组合批准、真实材料匹配和独立监护。单日股票和期权批次均不适用。仅在指定断网 Docker、只读根、非特权用户、全新可写临时副本根目录执行，固定 SIMULATOR/A、LIVE_ENABLED=false、ALLOW_OPTIONS=false。使用 Python 3.12、Node 24.15.0、npm 11.16.0 和已核离线缓存。上述 isolation.sh 只读挂载为 /check.sh。OVERNIGHT_CHECK_LOG 和 OVERNIGHT_CHECK_EXIT 取本批管理员核验原始日志路径与退出码。脚本检查不能替代授权或监护。逐段保留输出和退出码。

```sh
sh apps/web/overnight/offline.sh generate
sh apps/web/overnight/offline.sh unit
sh apps/web/overnight/offline.sh browser
```

生成器对两个市场、两种情景、两条路径共调用八次 #40 的 `overnight.replay`。用原返回值和格式化方法生成本地文件，无前端账算和外部服务。保持 index.html、app.js 和 app.css 同目录。浏览器段及查看需本版已核的浏览器、运行库、字体和独立监护。仅在获准的隔离图形环境查看。

```sh
LD_LIBRARY_PATH="$CHROME_LIBS" "$CHROME_PATH" "file://$PWD/apps/web/dist/overnight/index.html"
```

## 专项

- `unit` 检查六列双语词表，并将生成文件逐点对照重新调用的 #40 回放。单独再核后者的命令为 `python -B -m unittest -v apps.web.overnight.regression`，需先生成。正常第 7 点发卖出信号，第 8 点应卖清。两地分别仅改第 8 点报价的可用时间为截止后 1 ms 或价格为 None，应报 NOT_VISIBLE 或 INVALID_PRICE。第 8、9 点均无成交，现金、股数、费用保持买入后值，第 9 点有效估值与持有基准一致。
- `browser` 在 1280、360、320 像素核默认中文、缺价时双向换语、两语恢复正常和英语刷新。每步比对两市全部行与峰谷字段。页面请求检查无法替代独立进程树监护。输出对照检查页面映射，独立账算见 #40 的专项。
- 不接券商、交易或期权。撤回时停用本页产物，反向提交本目录增量。
