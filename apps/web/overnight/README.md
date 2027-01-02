# 跨日股票回测与三档成本

每个市场一只合成股票，US-S 用 USD，HK-S 用 HKD，互不合计。默认简体中文，支持英语切换，沿用 #37 的样式和词表机制及 #31 的 `quantlab.language` 偏好。浏览器可能隔离不同本地文件的存储，无法保存时显示提示。

选择「正常行情」或「缺开盘价」对照策略和买入持有。每列按 UTC 展示 3 月 6 日和 3 月 9 日的九个估值截止时点，费用为累计值，权益已扣费。缺开盘价时第 5 点权益、全程最大回撤与峰谷时间均为 NA，表示缺数据。保留该点累计费用和后续有效估值，仍可按末值显示净收益。

成本默认为 1×。选择 0×、1× 或 2× 会同步切换两市两账的汇总和逐点表，保持当前行情情景。换语保留情景和成本档。半价差与滑点已计入成交价，手续费单列。双边成交额不含手续费，双边换手率以初始权益为分母，不除以二。持有账没有卖出时卖出金额为 0.00，零成本档的三项费用也为 0.00。缺档、缺账、缺字段或版本错位时撤下该市场两张表并提示，另一市场独立判定。

## 准备

本增量从 #41 `f3ed8f5e` 分出。先锁定本次获准的完整 HEAD，再从仓库根目录导出至仓外新目录。仅使用本地已有的 Git 对象。`stage.sh` 固定 #31、#37 和 #45 完整提交并核 #45 的父为 #40。原报告及统一导航仍用原版本，不能混用此版数据。缺件、漂移或任一步失败即停。

```bash
bash apps/web/overnight/stage.sh "$STAGE"
```

## 生成与查看

仅限本组合另获适用批准、独立监护就绪的指定断网 Docker、只读根、非特权用户、全新可写临时副本根目录。固定 SIMULATOR/A、LIVE_ENABLED=false、ALLOW_OPTIONS=false。使用 Python 3.12，逐段保留输出和退出码，首错即停。先在获准范围内做无浏览器回测，第二条须已具备获准的 pytest。

```sh
python -B -m backend.backtest.overnight_costs
python -B -m pytest -q -p no:cacheprovider tests/backtest/test_overnight_costs.py
```

页面阶段另须本版真实材料匹配，使用 Node 24.15.0、npm 11.16.0 和已核离线缓存。将导出的 isolation.sh 只读挂载为 /check.sh。OVERNIGHT_COSTS_CHECK_LOG 和 OVERNIGHT_COSTS_CHECK_EXIT 取本批管理员核验原始日志路径与退出码。脚本检查不能替代授权或监护。

```sh
sh apps/web/overnight/offline.sh generate
sh apps/web/overnight/offline.sh unit
sh apps/web/overnight/offline.sh browser
```

生成器对两个市场、两种行情、两账、三档成本共调用 24 次 `overnight.replay`，每次把同一个回放对象交给 #45 的 `overnight_costs.summary` 取九个字段。正常行情的 12 行对应上游命令，缺价的 12 行用同一函数和去掉第 5 点的行情得到。页面不重算。入口为 `apps/web/dist/overnight/index.html`，与 app.js 和 app.css 保持同目录。浏览器段及查看需本版已核的浏览器、运行库、字体和独立监护。仅在获准的隔离图形环境查看。

```sh
LD_LIBRARY_PATH="$CHROME_LIBS" "$CHROME_PATH" "file://$PWD/apps/web/dist/overnight/index.html"
```

## 专项

- `unit` 检查六列双语词表，并将生成文件逐点对照重新调用的 #40 回放。单独再核后者的命令为 `python -B -m unittest -v apps.web.overnight.regression`，需先生成。正常第 7 点发卖出信号，第 8 点应卖清。两地分别仅改第 8 点报价的可用时间为截止后 1 ms 或价格为 None，应报 NOT_VISIBLE 或 INVALID_PRICE。第 8、9 点均无成交，现金、股数、费用保持买入后值，第 9 点有效估值与持有基准一致。
- `unit` 另逐项对照 #45 汇总，核真零、错档、缺结果、缺字段和错型。独立手算见 #45 专项。
- `browser` 在 1280、360、320 像素核默认中文、三档双语切换、两语恢复正常和英语刷新。逐步比对两市全部行与峰谷字段。在内存分别删零成本策略手续费、缺价双倍成本持有账和正常行情默认档，核缺失提示、旧金额和时点消失、另一市场保留，以及恢复后的真零。页面请求检查无法替代独立进程树监护或连续实帧。
- 不接券商、交易或期权。撤回时停用本页产物，反向提交本次增量，恢复 #41 输入与读法。
