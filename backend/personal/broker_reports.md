# 本地合成券商回报

仅供串行离线回放。来源为 `IBKR` 或 `TIGER`，由调用方指定并与包内来源复比。两种布局均为项目合成样本，未验证真实券商格式。仅接受 SIMULATOR/A，实盘和期权开关均须为 false。转换不持有发送、签发或记账入口。

独立版提供本地 Python 转换和固定样本读取函数，不启动服务。ADR 0005 的运行装配、同源 `GET /api/broker-reports` 和工作台展示仅适用于联合版。

## 股票

从 [IBKR 样本](../../tests/personal/fixtures/ibkr_stocks.json) 或 [老虎样本](../../tests/personal/fixtures/tiger_stocks.json) 选取单个市场对象，以 UTF-8 JSON 字节交给 `backend.personal.broker_reports.convert_stock(source, raw)`。返回不可变 `StockReport`。订单、成交和持仓均按股，持仓为快照。成交价与费用均为原币最小单位，费用币种须与合约一致。样本费用只用于转换校验，不叠加到账户演示成本。

| 合约 | 股数 | 手数 | 币种 | 每股价格 | 总费用 |
|---|---:|---:|---|---:|---:|
| US-S | 10 | 10 | USD | 1000 | 125 |
| HK-S | 200 | 2 | HKD | 2000 | 230 |

## 原委托核对

同次串行回放共用一个 `StockReports` 实例。收件必须传入独立的只读原委托，原两参调用会报 `TypeError`。调用方在读取回报前从受信本地计划选定原件，不能按回报补齐。样本核对不证明真实券商身份或委托来源。

```python
from backend.personal.broker_reports import OriginalStockOrder, StockReports
from backend.simulator.markets.evidence import Config

original = OriginalStockOrder(
    source="TIGER", config=Config("SIMULATOR", "A", False, False, "HK-S"),
    order_id="O-HK", venue="SIM-HK-EQ", instrument_id="HK_SYNTH",
    currency="HKD", side="BUY", shares=200, lots=2, limit_minor=2000,
)
reports = StockReports()
# raw 为上方老虎样本中 HK-S 对象的 UTF-8 JSON 字节
first = reports.receive("TIGER", raw, original=original)
```

每次先转换并核来源、环境、账户、双开关、单号、市场合约、交易所、标的、币种及方向，再核股数、手数和限价。IBKR 按股，TIGER 另核报文中的手数。持仓快照不参与成交量计算。限价须为正整数本币分且对齐最小价位。买价不高于限价，卖价不低于限价，等价均可。撤单、拒单仍须核原件且不得带成交。

错件抛出 `ValueError`，不占订单号或成交号。通过后才按来源、账户、订单号留存原委托和规范化回报。二者均相同的重投返回 `None`。同键换件（含改成仍可成交的另一限价）或同来源同账户下成交号跨单复用均拒绝，保留首件。每单只支持一次全成或无成交撤拒，不跨进程去重。

定向对照见 `tests/personal/test_broker_reports.py`。两来源分别按美股 1000 美分、港股 2000 港分核买卖。每档为 1 美分或 5 港分。先送越限一档的错件，再用相同订单号和成交号送等价或优价一档的正件，重投只收一次。另核订单与成交股数同步翻倍、手数仍自洽的错件。

## 期权

`backend.options.broker_reports.convert_option(source, raw, *, route, context)` 的路由和上下文由本地计划独立给出。[样本生成与拒绝对照](../../tests/options/test_option_broker_reports.py) 使用 market-v2 的四个合约。结果为只读 `OptionReport`，状态固定为 `OPTIONS_DISABLED`。权利金总额按张数、报价、乘数相乘，交割股数按张数与每张交割股数相乘。缺乘数或交割物即拒绝。

## 固定样本只读字段

`backend.personal.broker_view.broker_reports()` 无参数，一次返回包含两来源的字典。每次从固定 market-v2 样本构造两种本地布局，经上述转换后取值。期权上下文只取 `fixtures/synthetic/options/market.json` 的 `context`，独立于报文和模拟账户。未接收外部输入，不访问模拟账库。

### 工作台只读字段

联合版通过同源回环 `GET /api/broker-reports` 一次返回完整 JSON。请求无参数、无请求体。工作台切换来源或语言时只读取本次结果，回报不计入模拟账户或策略盈亏。

顶层固定为 `synthetic=true`、`connected=false`、`live_enabled=false`、`allow_options=false` 和 `sources`。后者为数组，依次两项，各含 `source`（`IBKR`、`TIGER`）、`stocks` 和 `options`。两来源数值相同，切换时仅选择对应项。以下为每项的数组预期，非运行输出。

每次读取先独立取齐四份固定 BUY 原委托，然后用本次专属的同一个 `StockReports` 接收四份股票回报。仅收件成功才标记 `match_status="MATCHED"`。原限价 `limit_minor` 取自委托，成交价 `fill_price_minor` 取自实际转换的成交，均为每股本币分。展示样本限价比成交价高一档，与上方等价专项分开。持仓已含美股原有 7 股、港股原有 100 股。费用为整笔本币分。

```json
[
  {"contract_id":"US-S","instrument_id":"SYNTH","currency":"USD","filled_shares":10,"position_shares":17,"fee_minor":125,"match_status":"MATCHED","limit_minor":1001,"fill_price_minor":1000},
  {"contract_id":"HK-S","instrument_id":"HK_SYNTH","currency":"HKD","filled_shares":200,"position_shares":300,"fee_minor":230,"match_status":"MATCHED","limit_minor":2005,"fill_price_minor":2000}
]
```

`options` 的交割总股数等于张数乘每张交割股数。计价乘数单列。

```json
[
  {"contract_id":"US-C","instrument_id":"SYNTH-C10","currency":"USD","contracts":1,"multiplier":100,"shares_per_contract":100,"deliverable_shares":100,"status":"OPTIONS_DISABLED"},
  {"contract_id":"US-P","instrument_id":"SYNTH-P12A","currency":"USD","contracts":3,"multiplier":37,"shares_per_contract":75,"deliverable_shares":225,"status":"OPTIONS_DISABLED"},
  {"contract_id":"HK-C","instrument_id":"HK_SYNTH-C20","currency":"HKD","contracts":2,"multiplier":50,"shares_per_contract":50,"deliverable_shares":100,"status":"OPTIONS_DISABLED"},
  {"contract_id":"HK-P","instrument_id":"HK_SYNTH-P18A","currency":"HKD","contracts":3,"multiplier":40,"shares_per_contract":60,"deliverable_shares":180,"status":"OPTIONS_DISABLED"}
]
```

任一路缺件、错绑、越限或转换失败，函数抛出 `ValueError("BROKER_REPORTS_UNAVAILABLE")`，整批无返回值。下一次调用重新核对全批。仅在联合版中，GET 将此错误映射为 HTTP 503 和 `{"error":"BROKER_REPORTS_UNAVAILABLE"}`，工作台清空两来源旧值。

## 专项

在获准的指定机断网隔离环境中，从仓库根执行。两份专项覆盖本地转换和固定样本函数，HTTP、页面及账库隔离须在联合版另验。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_broker_reports.py tests/options/test_option_broker_reports.py
```
