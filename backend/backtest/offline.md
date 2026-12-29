## 个人版离线股票回测

Relay 可直接将独立的 JSON 请求体交给 `backend.backtest.offline.run(config)`，原样返回结果。建议同源 `POST /api/backtest`，由 Relay 接线，失败时捕获 `ValueError` 并返回 400。与 `/api/control`、模拟账户和模拟器完全分离。输入只含两市参数，无需读取当前账户或会话配置。

```json
{"US-S":{"qty":10,"min_move_bps":0},"HK-S":{"qty":100,"min_move_bps":0}}
```

两市均必填，股数为 1 至 999999999 的整数，港股按 100 股递增。涨幅阈值为 0 至 10000 的整数基点。字段增减、类型错误或期权路由均拒绝整次请求。以下是上例的手算响应，未实测。

```json
{
  "mode":"BACKTEST",
  "config":{"US-S":{"qty":10,"min_move_bps":0},"HK-S":{"qty":100,"min_move_bps":0}},
  "metrics":[
    {"strategy":"trend-2-v1","route":"US-S","currency":"USD","net_minor":1760,"return_bps":18,"fees_minor":200,"max_drawdown_bps":21,"closed_trades":1,"win_rate_bps":10000},
    {"strategy":"trend-2-v1","route":"HK-S","currency":"HKD","net_minor":7800,"return_bps":78,"fees_minor":200,"max_drawdown_bps":16,"closed_trades":1,"win_rate_bps":10000}
  ]
}
```

按顺序展示两行，不换汇。金额为原币分，比例四舍六入、恰半取偶到整数基点。胜率只计已完成买入且已全部卖出的往返，扣除双边费用后严格盈利才算赢。无闭合样本返回 `closed_trades=0`、`win_rate_bps=null`，页面留空。阈值都改为 102 时两市均无交易，其他四项为真零。美股 1 股、阈值 0 时净亏 4 分，1 笔闭合、胜率为数值 0。

### 回放与复核

固定使用 #34 `3fa86ac0` 的 `micro-129-v1` 合成分钟样本、种子 129，每市一日一只股票，初资各 1000000 原币分。沿用买入持有对照，不做训练、调参或样本外推断。两根连续闭合线涨幅严格超过阈值时目标为配置股数，否则为 0。只在下一指定报价估算一次，港股跨午休。每边价格已包含一档半价差和一档滑点，另计每笔 100 分。回撤沿用初资、末根闭合线、末笔报价三点的峰谷跌幅。估算卖出只更新本次内存回测，不发交易指令。

- USD 预期 10 股，买 10102 分、卖 10298 分，扣两笔费用后净 1760 分。权益低点 997880 分，回撤 21.2 基点。
- HKD 预期 100 股，买 1010 分、卖 1090 分，扣两笔费用后净 7800 分。权益低点 998400 分，回撤 16 基点。

仅在获准的指定断网隔离环境和独立监护下从仓库根目录执行。命令行仅输出 JSON，无数据库、网页或服务依赖。第二条命令同时对照零胜率与空胜率。

```sh
python -B -m backend.backtest.offline
python -B -m backend.backtest.offline --us-qty 1 --hk-min-move-bps 102
python -B -m pytest -q -p no:cacheprovider tests/backtest/test_offline.py
```
