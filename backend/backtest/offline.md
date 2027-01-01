## 个人版离线股票回测

同源 `POST /api/backtest` 先校验两市参数。参数错误时返回 400 `INVALID_BACKTEST`，不读库。参数合法后才读取并核验模拟器运行状态。若状态为 `RUNNING` 或无法判定，服务在加载 bt 前返回 503 `BACKTEST_ENGINE_UNAVAILABLE`。若模拟仍在运行，请确认暂停后手动重试。状态检查通过后，服务仅将本次两市参数交给 `backend.backtest.offline.run(config)`，原样返回结果。仅普通版使用 bt，与 `/api/control`、已保存策略的 `GET /api/strategy-replay`、只读期权回放和模拟账户分离。

```json
{"US-S":{"qty":10,"min_move_bps":0},"HK-S":{"qty":100,"min_move_bps":0}}
```

两市均必填，股数为 1 至 999999999 的整数，港股按 100 股递增。涨幅阈值为 0 至 10000 的整数基点。字段增减、类型错误或期权路由均拒绝整次请求。以下是上例的手算响应，未实测。

```json
{
  "mode":"BACKTEST",
  "engine":{"name":"bt","version":"1.4.1"},
  "config":{"US-S":{"qty":10,"min_move_bps":0},"HK-S":{"qty":100,"min_move_bps":0}},
  "metrics":[
    {"strategy":"trend-2-v1","route":"US-S","currency":"USD","initial_minor":1000000,
     "drawdown_points":[
       {"at":"2026-03-06T14:33:00.002Z","equity_minor":997880},
       {"at":"2026-03-06T14:33:01.002Z","equity_minor":1001760}
     ],
     "trades":[
       {"side":"BUY","qty":10,"at":"2026-03-06T14:32:01.002Z","price_minor":10102,"fee_minor":100},
       {"side":"SELL","qty":10,"at":"2026-03-06T14:33:01.002Z","price_minor":10298,"fee_minor":100}
     ],
     "buy_outcome":"FILLED","net_minor":1760,"return_bps":18,"fees_minor":200,"max_drawdown_bps":21,"closed_trades":1,"win_rate_bps":10000},
    {"strategy":"trend-2-v1","route":"HK-S","currency":"HKD","initial_minor":1000000,
     "drawdown_points":[
       {"at":"2026-01-05T05:01:00.002Z","equity_minor":998400},
       {"at":"2026-01-05T05:01:01.002Z","equity_minor":1007800}
     ],
     "trades":[
       {"side":"BUY","qty":100,"at":"2026-01-05T05:00:01.002Z","price_minor":1010,"fee_minor":100},
       {"side":"SELL","qty":100,"at":"2026-01-05T05:01:01.002Z","price_minor":1090,"fee_minor":100}
     ],
     "buy_outcome":"FILLED","net_minor":7800,"return_bps":78,"fees_minor":200,"max_drawdown_bps":16,"closed_trades":1,"win_rate_bps":10000}
  ]
}
```

每市仅回放一次。`metrics[]` 各行的 `initial_minor` 取自该次 `Replay.initial`，`trades` 按同一份 `Replay.trades` 的成交顺序列出合成成交，与模拟账户分离。未买入时返回空数组，买入未平时仅列买入。方向 `side` 为 `BUY` 或 `SELL`，`qty` 为正整数股数，`at` 为成交时刻（UTC，毫秒精度，末尾 `Z`）。初资、每股成交价 `price_minor` 和每笔费用 `fee_minor` 均为该行 `currency` 的整数分，逐笔费用已计入 `fees_minor` 和净额。

按顺序展示两行，不换汇。金额为原币分，比例四舍六入、恰半取偶到整数基点。胜率只计已完成买入且已全部卖出的往返，扣除双边费用后严格盈利才算赢。无闭合样本返回 `closed_trades=0`、`win_rate_bps=null`，页面留空。阈值都改为 102 时两市均无交易，其他四项为真零。美股 1 股、阈值 0 时净亏 4 分，1 笔闭合、胜率为数值 0。

每市的 `metrics[].buy_outcome` 取自本次回测。固定样本每市最多一次买入，成交须匹配买入决策和下一指定报价。卖出失败或尚未平仓均保留 `FILLED`。未成交时原样返回该报价的 `Point.reason`，包括 `MISSING`、`NOT_VISIBLE` 等。无有效决策或买入未成交且原因缺失时返回 `UNFILLED`。仅有明确零目标且从未发出买入信号时返回 `NOT_TRIGGERED`。

| 手算输入（美股 / 港股） | US-S | HK-S |
|---|---|---|
| 10 / 100 股，阈值 0 bp | `FILLED` | `FILLED` |
| 100 / 1100 股，阈值 0 bp | `CASH`，含费需 1010300 美分 | `DEPTH`，先超出 1000 股深度 |
| 10 / 100 股，阈值 102 bp | `NOT_TRIGGERED` | `NOT_TRIGGERED` |

### 执行引擎

普通回测的 HTTP 和命令行成功结果可带顶层 `engine`。名称取自本次加载的模块，版本复用原有的 `version("bt")` 核验值。若模块另有版本声明，须与该值一致。两市都完成回放、核账且来源一致才附上该字段，未成交也可完成回放。`metrics[].strategy` 仍是策略名。

旧结果或来源无法确认时省略 `engine`。缺失、异常或不匹配时不显示已使用 bt，也不另发请求核版。依赖核验或回放失败仍整批报错，不切换引擎。

### 三点回撤

普通回测每市从 `initial_minor` 起算，初资没有时刻。`drawdown_points` 按顺序列出同次 `Replay.drawdown` 使用的后两点，即末根闭合线（U4/H4）和末笔报价（U5/H5）。`at` 为固定采样时刻（UTC 毫秒），`equity_minor` 为该市当时的原币权益整数分。仅在这三点上按历次最高权益计算最大跌幅，转为基点后取整，恰半取偶。该值独立于模拟账户，也不取盘中其他点。

未买入且估值有效时，三点均等于初资，回撤为 0。任一采样权益未知时保留该点时刻，`equity_minor` 和整行的 `max_drawdown_bps` 为 `null`，其他已知点照列。仅末根闭合线缺价时，末笔报价仍可确定净额。

### 引擎与离线依赖

采用 [pmorissette/bt v1.4.1](https://github.com/pmorissette/bt/tree/24633de9cc1b1cf6d61195b43ab9a8ac3e484cca)（[MIT](https://github.com/pmorissette/bt/blob/24633de9cc1b1cf6d61195b43ab9a8ac3e484cca/LICENSE)，[PyPI](https://pypi.org/project/bt/1.4.1/) 要求 Python ≥3.9）。[Backtrader 1.9.78.123](https://pypi.org/project/backtrader/1.9.78.123/) 标明 GPLv3+，分类器到 Python 3.7，无法从本仓库确认分发兼容性。[vnpy_ctastrategy 1.5.1](https://pypi.org/pypi/vnpy_ctastrategy/1.5.1/json) 要求 vnpy ≥4.4，[vnpy 4.6](https://pypi.org/pypi/vnpy/4.6.0/json) 要求 Python ≥3.13，[4.4](https://pypi.org/pypi/vnpy/4.4.0/json) 带 PySide6 和 TA-Lib。bt 可直接接收内存行情，无需交易网关。项目许可不变。

1. `event_engine.simulate` 按固定 UTC 可见时刻向每市独立的 [Backtest.run](https://github.com/pmorissette/bt/blob/24633de9cc1b1cf6d61195b43ab9a8ac3e484cca/bt/backtest.py#L408-L452) 提供单列价格表。引擎逐行更新组合，调用 `Strategy.run → AlgoStack → on_event`。回调仅按 `book.now` 取本行及已见前一根线。缺价时仅为保持引擎内部持仓连续而沿用既往记账价，首行空仓占位为 0。该行不能决策或成交，对外权益为 NA。
2. 报价仅消费一次待估量。通过时点及深度检查后，[Security.outlay / transact](https://github.com/pmorissette/bt/blob/24633de9cc1b1cf6d61195b43ab9a8ac3e484cca/bt/core.py#L1754-L1838) 分别计算资金需求和记账。引擎按全宽的一半计价，基础档全宽为四个最小跳动。价差和滑点只拆列，现金另扣佣金。对账取引擎实际现金、仓位、费用、价差和权益，分币或股数有小数、超出安全整数范围、核账不符或漏行即拒绝。用原 `_metrics` 计算展示指标，不取引擎的日频统计。
3. 任一市失败时整单返回 HTTP 503，固定 `error=BACKTEST_ENGINE_UNAVAILABLE`，不带旧值或单市结果。引擎失败时命令行非零退出，无旧引擎回退。页面应清除两市的指标和明细。

仅在下列情况附加顶层字符串 `reason`。其他错误（如构造时的普通取值错误）沿用 `{"error":"BACKTEST_ENGINE_UNAVAILABLE"}`。缺失或未知原因均按通用失败处理，不自动暂停、重试或探测依赖。

| `reason` | 服务端依据 |
|---|---|
| `RUNNING` | 已核实模拟器正在运行，需手动暂停后再试 |
| `STATUS_UNAVAILABLE` | 无法读取或核验模拟器运行状态 |
| `DEPENDENCY_UNAVAILABLE` | 锁定版本检查、依赖加载或回放过程中延迟导入失败 |
| `RECONCILIATION_FAILED` | 安全整数、成交核账或回放时点完整性检查失败 |

[候选锁](requirements.txt) 对齐现有测试依赖的 CPython 3.12、Linux x86_64。摘要来自 PyPI 各版本 JSON 的 wheel 元数据，例如 [bt](https://pypi.org/pypi/bt/1.4.1/json) 和 [ffn](https://pypi.org/pypi/ffn/1.4.1/json)。已完成备料，静态核对结果一致。整批仍处于隔离状态，获准启用 0/24 件。依赖解析尚未实测。另批核来源、授权、传递依赖、原件完整性、逐件 SHA-256、离线索引和许可声明，由非制包方复核。仅用已审二进制轮子，不在启动时下载或安装。保留上游版权及许可。

bt 导入时会加载绘图库，虽无绘图调用，仍须复核冷启动、临时缓存、字体发现及原生库成本。预置无界面 `MPLBACKEND=Agg` 和隔离的临时 `MPLCONFIGDIR`，勿指向账户目录。复核 [Pillow 13.0.0 的 ImageMath 通告](https://osv.dev/vulnerability/GHSA-rr9w-vmjp-9cg9)，本入口只接整数参数和固定行情，不读图像或调用 ImageMath。候选锁不代表风险已获豁免。

### 回放与复核

固定使用 #34 `3fa86ac0` 的 `micro-129-v1` 合成分钟样本、种子 129，每市一日一只股票，初资各 1000000 原币分。沿用买入持有对照，不做训练、调参或样本外推断。两根连续闭合线涨幅严格超过阈值时目标为配置股数，否则为 0。只在下一指定报价估算一次，港股跨午休。每边价格已包含一档半价差和一档滑点，另计每笔 100 分。回撤沿用初资、末根闭合线、末笔报价三点的峰谷跌幅。估算卖出只更新本次内存回测，不发交易指令。

- USD 预期 10 股，买 10102 分、卖 10298 分，扣两笔费用后净 1760 分。权益低点 997880 分，回撤 21.2 基点，回包取整为 21。
- HKD 预期 100 股，买 1010 分、卖 1090 分，扣两笔费用后净 7800 分。权益低点 998400 分，回撤 16 基点。

默认档双边成交额除以初资，USD 换手 20.4%，HKD 换手 21%。成本倍数 0、1、2 的策略净额手算分别为 USD 2000、1760、1520 分和 HKD 10000、7800、5600 分。各一笔闭合。差分以 `micro.replay` 为独立参照，任一点输入依据、信号、拒绝原因、逐笔、现金、持仓、权益、换手、分币指标或截断及扰动前缀不同即失败。持有基准与成本倍数仅用于测试。

以下均 **NOT RUN**。仅在本版获准、指定断网只读容器、双关及独立监护就绪后，从仓库根目录使用已核环境。先预置上述依赖。专项另需[原测试依赖](../../tests/data/requirements.txt)。命令行仅输出 JSON，无数据库、网页或服务依赖。第二条命令同时对照零胜率与空胜率。

```sh
python -B -m backend.backtest.offline
python -B -m backend.backtest.offline --us-qty 1 --hk-min-move-bps 102
python -B -m pytest -q -p no:cacheprovider tests/backtest/test_offline.py tests/backtest/test_event_engine.py
python -B -m pytest -q -p no:cacheprovider tests/personal/test_http.py -k offline_backtest
```

HTTP 专项自行启动回环服务，勿与工作台并行。带页面启动沿用[原入口](../../ops/personal/README.md)，获准后在独占空目录挂载的新案执行 `sh ops/personal/offline.sh start-new`，暂停态提交文首参数。回滚撤销本次代码提交及该版独立依赖，不改账户或库。
