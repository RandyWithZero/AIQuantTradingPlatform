# 本地合成券商回报

仅供串行离线回放。来源为 `IBKR` 或 `TIGER`，由调用方指定并与包内来源复比。两种布局均为项目合成样本，未验证真实券商格式。仅接受 SIMULATOR/A，实盘和期权开关均须为 false。转换不持有发送、签发或记账入口，ADR 0005 的运行装配保持不变。

## 股票

从 [IBKR 样本](../../tests/personal/fixtures/ibkr_stocks.json) 或 [老虎样本](../../tests/personal/fixtures/tiger_stocks.json) 选取单个市场对象，以 UTF-8 JSON 字节交给 `backend.personal.broker_reports.convert_stock(source, raw)`。返回不可变 `StockReport`。订单、成交和持仓均按股，持仓为快照。成交价与费用均为原币最小单位，费用币种须与合约一致。样本费用只用于转换校验，不叠加到账户演示成本。

| 合约 | 股数 | 手数 | 币种 | 每股价格 | 总费用 |
|---|---:|---:|---|---:|---:|
| US-S | 10 | 10 | USD | 1000 | 125 |
| HK-S | 200 | 2 | HKD | 2000 | 230 |

同次回放共用一个 `StockReports` 实例，调用 `receive(source, raw)`。按来源、账户、订单号留存首件，规范化结果相同的重投返回 `None`。同键改值或同来源同账户下成交号跨单复用抛出 `ValueError`，保留原件。未知状态在写入去重表前拒绝。每单只支持一次全成或无成交的撤单、拒单。没有部分成交累加或跨进程去重。

## 期权

`backend.options.broker_reports.convert_option(source, raw, *, route, context)` 的路由和上下文由本地计划独立给出。[样本生成与拒绝对照](../../tests/options/test_option_broker_reports.py) 使用 market-v2 的四个合约。结果为只读 `OptionReport`，状态固定为 `OPTIONS_DISABLED`。权利金总额按张数、报价、乘数相乘，交割股数按张数与每张交割股数相乘。缺乘数或交割物即拒绝。

## 专项

仅在获准且独立监护和指定断网隔离就绪后，从仓库根执行。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_broker_reports.py tests/options/test_option_broker_reports.py
```
