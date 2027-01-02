# 合成期权链预览

仅用于 [ADR 0002](../../docs/adr/0002-option-preview.md) 的离线合成场景。
依赖 Python 3.12 和共享契约测试使用的 jsonschema 4.10.3。
在隔离测试容器的仓库根目录执行 `python -m pytest tests/options -q`。

## 重放固定样例

```python
import json
from pathlib import Path
from backend.options.chain import Context, build_chain

sample = json.loads(Path("fixtures/synthetic/options/chain.json").read_text())
context = Context(**sample.pop("context"))
rows = build_chain(**sample, context=context)
for row in rows:
    print(row.instrument.expiry, row.instrument.strike, row.premium_total_usd,
          row.deliverable_shares, row.expiry_state, row.status)
```

样例中上下文模拟可信入口。调用方应独立提供上下文，先拒绝重复 JSON 键，再传入已解码的对象。
单条校验使用 `preview_option(value, context=context, as_of=sample["as_of"])`。
两个入口均限定 SIMULATOR/A、版本 1.0.0 和双开关关闭。
链中每个到期日只接收一份 [v1 模板](../../contracts/v1/option-preview.schema.json)，
每行按到期日、执行价和方向区分。固定的 SYNTH-CALL 标识不能单独用作行键。

行情样例取自 `contracts/v1/examples/quote.json`，要求非延迟、合成来源及
`0 ≤ age_ms < 5000`。以分为单位，局部随机数生成器按种子从 1 到 5 取整数百分比，
乘以标的价后向下取整，步长至少一分。按模板执行价与上下各一步生成三行。
权利金是固定测试输入，无估值含义。种子 7、标的 10.00 USD 时，每组执行价依次为
9.70、10.00、10.30 USD/股。下表各行给出每个执行价独立预览的结果。

|样例与 UTC 到期日|张数|USD/报价单位|报价单位/张|股/张|名义权利金 USD|合计交割股数|
|---|---:|---:|---:|---:|---:|---:|
|标准 2026-02-20|1|1.00|100|100|100.00|100|
|调整 2026-03-20|3|1.25|37|75|138.75|225|

权利金按整数分 × 张数 × 乘数计算。股数只按每张交割股数 × 张数计算。
`EQUAL_COUNTS` 与 `DIFFERENT_COUNTS` 仅比较两项数值，不能据此认定调整历史。
v1 未定义调整生效日、行权方式、到期时刻或结算规则。UTC 到期日当天从
00:00:00.000 到 23:59:59.999 标记为 `EXPIRY_DATE`，前后分别为
`BEFORE_EXPIRY_DATE`、`AFTER_EXPIRY_DATE`。全部结果恒为 `OPTIONS_DISABLED`。
交割股数仅描述条款，无交易、行权、结算或持仓变动。

## 拒绝

无效输入抛出 `Rejected`，整链不返回部分结果。调用方保留原始输入。
`reasons[0]` 为首码。范围、配置及版本检查先于结构。单条结构诊断按以下顺序保留全部命中项。

|拒绝码|条件|
|---|---|
|OPTION_MULTIPLIER_INVALID|缺少乘数或乘数不符合正整数字符串格式|
|OPTION_DELIVERABLE_INVALID|交割物缺失、单位错误、非 SYNTH 股份、含现金或组合等|
|SCHEMA_INVALID|其余结构、日历、金额、方向、币种或生成的执行价越界等错误|

空模板列表与重复到期日分别返回 `MISSING_TEMPLATE`、`DUPLICATE_EXPIRY`。
无行情、延迟、未来或过期行情分别返回 `QUOTE_MISSING`、`QUOTE_DELAYED`、
`QUOTE_FUTURE`、`QUOTE_STALE`。不补乘数、交割物或行情。

## 美港期权离线快照 v2

[ADR 0003](../../docs/adr/0003-market-snapshots.md) 的独立入口只接收单份合成 JSON 文本。
从受信测试计划选取期权路由和上下文，保留原始输入，避免先解码再编码丢失重复键。
以下示例用仓库已核对的样例集演示四份输入。v1 入口仍拒绝 PUT，两个版本不互转。

```python
import json
from pathlib import Path
from backend.options.chain import Context
from backend.options.market import preview_market

plan = json.loads(Path("fixtures/synthetic/options/market.json").read_bytes())
samples = json.loads(Path("contracts/market-v2/examples.json").read_bytes())
context = Context(**plan["context"])
for case in plan["cases"]:
    route = case["route"]
    row = preview_market(json.dumps(samples[route]), route=route, context=context)
    print(case["id"], row.status, row.currency, row.premium_total_minor, row.deliverable_shares)
```

|样例 ID 与方向|系列、标的及每股行权价|张数 × 每报价单位权利金（分）× 乘数|权利金绝对额|张数 × 每张交割股数|
|---|---|---|---|---|
|US-C-open · BUY CALL|标准 US-S，10 USD|1 × 100 × 100|100.00 USD|1 × 100 = 100|
|US-P-open · SELL PUT|调整 US-S，12 USD|3 × 125 × 37|138.75 USD|3 × 75 = 225|
|HK-C-open · BUY CALL|标准 HK-S，20 HKD|2 × 80 × 50|80.00 HKD|2 × 50 = 100|
|HK-P-open · SELL PUT|调整 HK-S，18 HKD|3 × 120 × 40|144.00 HKD|3 × 60 = 180|

仅限 2.0.0 的[固定规则](../../contracts/market-v2/rules.json)。标准和调整系列分别于
2026-03-06、03-09 当地零时生效。按独立期权日历校验普通日、半日、午休与休市。
美国 US-OPT / us-opt-2 用 America/New_York，权利金每档 5 美分。
香港 HK-OPT / hk-opt-2 用 Asia/Hong_Kong，每档 2 港分。
2026-03-20 当地交易截止分别为 15:45 和 15:30，均在当地 16:00 到期。
截止起拒绝为 `TRADING_ENDED`，到期起为 `EXPIRED`，未知日为 `CALENDAR_UNKNOWN`。

完整快照的提交判定恒为 `OPTIONS_DISABLED`，无提交方法。缺件抛出 `Rejected`，
双缺时 `reasons` 依次为 `OPTION_MULTIPLIER_INVALID` 和 `OPTION_DELIVERABLE_INVALID`。
缺报价字段为 `SCHEMA_INVALID`，错绑币种为 `BINDING_MISMATCH`。
六处引用只绑定静态条款。时点、方向、价格与数量逐次校验，不能凭引用证明行情新鲜或获得授权。
规则未定义行权方式和结算规则，预览不产生行权、指派、交割、资金或持仓变化。

在含完整仓库导出的隔离容器内执行
`python -m pytest tests/options/test_market.py -q -s -p no:cacheprovider`。
`REPLAY` 后依次为向量 ID、预期首码、实测首码、入口次数和调用其他后端模块的次数。
每个向量首读后重放两次，观测限当前线程的同步 Python 调用，跨模块交易状态须另行联测。
回退时停用 v2 读取，保留原始快照、规则及拒绝记录，经独立复核另提回退 PR。

## 四路买方单腿离线试算

在指定断网测试容器内，用已核 `tests/data/requirements.txt` 依赖，从仓库根运行：

```sh
python -B -m pytest -x -vv -s -p no:cacheprovider tests/options/test_long_only.py tests/backtest/test_personal.py::test_bad_cursor_route_and_lot
```

`backend.options.long_only.long_only_trial(route, observations, context=...)` 每次只收一条 US-C、US-P、HK-C 或 HK-P 路由与按到达顺序给出的 `(决策时刻 UTC 毫秒, market-v2 双边报价原字节)`。限 SIMULATOR/A、双关。合成样例见 [long-only.json](../../fixtures/synthetic/options/long-only.json)，首点后每秒一笔。快照中的方向和张数仅描述样例。每案初资 1000000 本币分，绝不卖开，无交割、交易账或提交接口，状态始终为 `OPTIONS_DISABLED`。

同号同文只计一次，冲突拒绝。缺边、延迟、过旧、闭市、截止或到期报价跳过。未来、乱序、错绑、错档拒绝。下一笔新报价的源时刻须晚于上次有效决策时刻。按当地交易段取首两个有效买卖价之和，第二个严格超过首个的 101% 才触发。第三笔按卖一买一张，第四笔按买一平仓，价格乘权利金乘数，每笔另扣 100 分，无额外滑点。平仓后余额跨段保留，信号与基准重置。报价不足、未触发、无买价和含费现金不足分别见 `INSUFFICIENT_DATA`、`NOT_TRIGGERED`、`NO_ENTRY`、`INSUFFICIENT_CASH`。未平即停止，保留一张和扣费后余额，`net_minor=None`，不跨段补价。

决策卡的美股 102/106、港股 125/127 分仅作算术对照，无法通过 ADR 0003 的 5 分、2 分档位。试算使用合规报价，保留错档拒绝。
