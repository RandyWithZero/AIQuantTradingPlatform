## 个人版合成股票信号 v1

沿用集成约定 `4052827d`。仅在获准的断网隔离环境、锁定依赖和独立监护齐备后，从仓库根目录调用。

```sh
python -B -c 'from backend.backtest.personal import predict; print([predict(r, 0, dict(model="offline", min_move_bps=b)) for r in ("US-S", "HK-S") for b in (101, 102)])'
python -B -c 'from backend.backtest.personal import frame; c=dict(strategy="demo", model="offline", route="US-S", qty=10, max_shares=200, max_order_minor=500000, stop_loss_bps=500); print([frame(c["route"], i, c) for i in range(6)])'
python -B -m pytest -x -q -p no:cacheprovider tests/backtest/test_personal.py
```

### 单独调用模型

单选字段 `model` 精确取 `offline`（默认阈值模型）或 `hold_only`（只观望）。仅在读取旧库配置时，缺少 `model` 键按 `offline` 解释，缺少 `min_move_bps` 按 0 解释。显式 null、空串、未知值、数组和非字符串一律拒绝。新请求显式传模型，当前回放沿用规范化后的八字段副本。历史首帧保留当时的模型，禁止套用当前选择。

`backend.backtest.personal.predict(route, index, config)` 只读下表本地合成行情。配置仅接受 `model` 和可选的整数 `min_move_bps`，不接收股数、账户、外部行情或执行字段。信号仅含 `route`、`at`、`action`。两市首帧在 101 bp 下 `offline` 为 BUY、`hold_only` 为 HOLD，在 102 bp 下均为 HOLD。第二帧涨幅均为 200 bp，阈值模型在这两档均为 BUY，策略仍为 HOLD、0 股。只观望模型也校验阈值和行情，每帧只返回 HOLD。下标 5 起返回 `None`。

模型调用失败报 `MODEL_ERROR`。错市场、错时点、非法方向或夹带股数报 `INVALID_SIGNAL`。两者均抛 `ValueError`，不缓存信号、不回退、不重试。接口为本地函数，不新增 HTTP 路由。

### 策略调用

集成时由 Relay 调用 `frame(route, index, config)`。整数下标从 0 开始，每秒一点，5 起返回 `None`。每点仅使用当时可见的合成原价与上一价，首点比较固定合成前收。首点时钟和卖一取自 `contracts/simulator-handoff/stock/` 两份样例，后四点供估值和止损检查。固定序列无随机、拟合或收益评选。

|路由|2026-03-09 首点 UTC|前收分|第 0 至 4 点原币分|示例股数 / 步长|
|---|---|---:|---|---|
|US-S|13:30:00.000Z|990|1000, 1020, 990, 950, 940|10 / 1|
|HK-S|05:00:00.000Z|1980|2000, 2040, 1980, 1900, 1880|200 / 100|

`offline` 比较涨幅是否严格超过整数基点阈值。模块允许配置可选 `min_move_bps`（0 至 10000，默认 0），沿用七字段配置即可。两市首点涨幅均为 10000/99 基点，阈值 101 时预期 BUY，102 时 HOLD。`demo` 只允许首点 BUY，数量取配置原值。以后均 HOLD、0 股，即使第二点上涨也不补单。第 3、4 点比首价低 5%、6%。

返回 `{at, price_minor, signal: {action, qty}}`。错误抛 `ValueError`（如 `MODEL_ERROR`、`INVALID_SIGNAL`），调用方应记录错误并停在出单前，禁止沿用上次信号。相同下标重读会返回相同内容，持久化游标、防重、风控、止损和执行由集成端负责。仅限本地 SIMULATOR/A 合成股票，双开关关闭。此模块不接账户、不计费、不生成订单。
