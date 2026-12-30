## 当前策略回放接口

同源 `GET /api/strategy-replay`，无参数、无请求体。服务端只取当次已保存的配置，经 `engine.settings` 校验并补齐旧版缺省的 `min_move_bps=0`，仅将这八个字段的副本传给 `backend.backtest.strategy_replay.run(config)`。禁止传入账户、历史首帧、游标、订单、数据库或控制器。失败返回 HTTP 503 和 `{"error":"STRATEGY_REPLAY_UNAVAILABLE"}`，页面撤下旧结果。

成功返回该函数的完整 JSON。以下为美股预期样例，未经运行。

```json
{
  "mode":"STRATEGY_REPLAY",
  "config":{"strategy":"demo","model":"offline","route":"US-S","qty":10,"min_move_bps":101,"max_shares":200,"max_order_minor":500000,"stop_loss_bps":500},
  "first_frame":{"route":"US-S","at":"2026-03-09T13:30:00.000Z","currency":"USD","model":"offline","action":"BUY","min_move_bps":101,"price_minor":1000,"reference_minor":990},
  "outcome":"FILLED","reason":null,"end_reason":"STOP_LOSS",
  "end_at":"2026-03-09T13:30:03.000Z","end_price_minor":950,
  "shares":10,"fees_minor":100,"net_minor":-600
}
```

从固定合成首帧、空仓、本币 1000000 分开始，按原模型和风险规则自动步进。取首次止损触发帧（`STOP_LOSS`，留仓）或末帧（`COMPLETE`）估值，不插入人工操作或卖出。时间为 UTC 毫秒，金额为原币整数分，净盈亏含费。港股 200 股、同阈值和限额预期止于 05:00:03，1900 港分，净额 −20100 港分。

首帧字段同状态接口，来源为本次回放。结果 `outcome` 限 `HOLD`、`REJECTED`、`FILLED`，仅拒单的 `reason` 为原拒因，其余为 null。观望及限额拒单走至末帧，股数、费用、净额均为 0。缺证或异常不得填零。

仅显示与当前已确认配置一致的结果。改参后撤显，迟回不得覆盖新结果。未保存表单、历史开仓依据及 `trend-2-v1` 趋势回测独立。此读取不发模拟控制或外部请求。

### 隔离回归

服务串行处理请求。每次读取一份校验过的持久配置，回放不暂停或推进模拟账户。运行中到期的正常自动步进仍可能在请求之间发生。核对无写入时使用暂停账户。

获本版回环专项许可、隔离及独立监护齐备后，从仓库根目录执行。当前 **NOT RUN**。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_strategy_replay_http.py
```

两市各先以 `offline` 0 基点开仓并暂停，再保存 101 基点达限配置。仅把模型改为 `hold_only`，回放应由成交变为观望，历史首帧不变。另核 `offline` 的 102 基点观望和 101 基点超限一分。逐次核保存回包、状态、传参、终点、费用与含费净额，检查回放期间原连接 SQL、执行入口计数、独立只读连接上的三表原行和 `data_version`。异常案核旧版七字段配置、异源与夹带参数拒绝、模型失效、配置错绑和读证中断。该专项限同进程回环，不能证明实际浏览器行为或全进程树隔离。

撤回时先撤页面入口，再撤本读口和回放函数。模拟库无需迁移。
