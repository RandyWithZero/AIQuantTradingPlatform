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
