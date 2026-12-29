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
