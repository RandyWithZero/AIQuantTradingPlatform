## 个人版合成股票信号 v1

沿用集成约定 `4052827d`。仅在获准的断网隔离环境、锁定依赖和独立监护齐备后，从仓库根目录调用。

```sh
python -B -c 'from backend.backtest.personal import frame; c=dict(strategy="demo", model="offline", route="US-S", qty=10, max_shares=200, max_order_minor=500000, stop_loss_bps=500); print([frame(c["route"], i, c) for i in range(6)])'
python -B -m pytest -q -p no:cacheprovider tests/backtest/test_personal.py
```

集成时由 Relay 调用 `frame(route, index, config)`。整数下标从 0 开始，每秒一点，5 起返回 `None`。每点仅使用当时可见的合成原价与上一价，首点比较固定合成前收。首点时钟和卖一取自 `contracts/simulator-handoff/stock/` 两份样例，后四点供估值和止损检查。固定序列无随机、拟合或收益评选。

|路由|2026-03-09 首点 UTC|前收分|第 0 至 4 点原币分|示例股数 / 步长|
|---|---|---:|---|---|
|US-S|13:30:00.000Z|990|1000, 1020, 990, 950, 940|10 / 1|
|HK-S|05:00:00.000Z|1980|2000, 2040, 1980, 1900, 1880|200 / 100|

`offline` 比较涨幅是否严格超过整数基点阈值。模块允许配置可选 `min_move_bps`（0 至 10000，默认 0），沿用七字段配置即可。两市首点涨幅均为 10000/99 基点，阈值 101 时预期 BUY，102 时 HOLD。`demo` 只允许首点 BUY，数量取配置原值。以后均 HOLD、0 股，即使第二点上涨也不补单。第 3、4 点比首价低 5%、6%。

返回 `{at, price_minor, signal: {action, qty}}`。错误抛 `ValueError`（如 `MODEL_ERROR`、`INVALID_SIGNAL`），调用方应记录错误并停在出单前，禁止沿用上次信号。相同下标重读会返回相同内容，持久化游标、防重、风控、止损和执行由集成端负责。仅限本地 SIMULATOR/A 合成股票，双开关关闭。此模块不接账户、不计费、不生成订单。
