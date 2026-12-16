# 美港期权静态回放 · option-history-1

只验证四条预先给定的合成历史。没有订单、回调、执行器、持久化或交易账接口。
输入来自 ADR 0003 的 market-v2 固定样本和独立历史文件。上下文与路由由测试计划指定。
仅限 SIMULATOR/A、双开关关闭。示例在完整导出的断网测试容器根目录运行。

```python
import json
from pathlib import Path
from backend.options.chain import Context
from backend.options.lifecycle import replay

fixtures = Path("fixtures/synthetic")
ctx = Context(**json.loads((fixtures / "options/market.json").read_bytes())["context"])
snapshots = json.loads(Path("contracts/market-v2/examples.json").read_bytes())
for route in ("US-C", "US-P", "HK-C", "HK-P"):
    raw = (fixtures / "option-lifecycle" / f"{route}.json").read_text()
    result = replay(json.dumps(snapshots[route]), raw, route=route, context=ctx)
    print(result.contract_id, result.currency, result.status, result.rows[-1])
```

## 事件与隔离

- 每个文件是一条历史。整批共享 version、source、contract_id、calendar_version、currency、position_sha256。事件按 id 的连续序号回放，at 是 UTC 毫秒，qty 为整数张。与原始历史一同保留完整 position 快照。position_sha256 覆盖快照全部字段，包括方向、数量、时点和价格。按 ASCII 键递归排序、无空白、无尾换行的 JSON 计算 SHA-256。去重后再核对程序中独立固定的整批摘要，未列入的历史不输出。市场引用本身无法证明实际持仓。
- POSITION 明示初始合成持仓并计一次带符号的权利金。PENDING 为待确认记录，CANCEL 仅撤销紧邻的同量待确认记录。两者没有经济增量。EXPLICIT_ONLY 只接受样本中明列的 EXERCISE（买方）或 ASSIGNMENT（卖方），不根据行情、除息或到期推断。REVERSE 按原 ID 完整冲回紧邻的指派或行权，再用新 ID 记录更正。只冲该笔，保留初始权利金。
- 交易时段内的早期事件沿用 v2 的独立日历。标准与调整是独立合约，分别从当地 3 月 6 日、9 日零时生效。调整零时前 1 ms 为 NOT_EFFECTIVE，零时及后 1 ms 均 SESSION_CLOSED。样本的首次持仓在 3 月 9 日交易时段。3 月 10 日半日市早期事件后，PUT 剩余两张。3 月 20 日美国 19:45Z、香港 07:30Z 停止交易，分别在 20:00Z、08:00Z 到期。OBSERVE 在到期前 1 ms，EXPIRY 在到期点，LAPSE 在后 1 ms 显式核销余量。三者均不产生交割。没有明示终态时不得自动补齐。
- 对固定 SIMULATOR/A 和 STATIC_SYNTHETIC，以含路由的 id 去重。重复原件计入 duplicates，包括终态后迟到的原件。不同载荷抛出 Conflict，original 和 incoming 保存两份规范文本。调用方须保留未改动的原始输入。其他隔离同样抛出 Rejected，reasons[0] 为首码，不返回部分结果。拒绝缺持仓、错绑、缺报价、缺交割物、未知条款、缺页、乱序、超量、现金或股份不足。重启时只可从完整原件重新计算。
- 返回 History 及不可变 rows，仅供 Relay 对照事件、Core 独立复算。状态恒为 OPTIONS_DISABLED。独立消费方需按完整来源和版本校验，禁止转成交易、预留或待办。此处的短仓仅为合成历史。未覆盖实际行权制度、清算、现金或多资产篮子、跨日历扩展、真实除息、定价、Greeks 和多腿成交。

## 固定试算

每条独立起始 300000 分、0 股。SHARES_AT_STRIKE 是本样本明示的试算约定。权利金按张数 × 报价分 × 乘数，买入负、卖出正。股数按事件张数 × 每张交割股数，买 CALL 和卖 PUT 为正。交割现金为带符号股数 × 每股执行价分的相反数。remaining 是原方向剩余张数。表内现金和压力损益均为该行币种的分。

|路由与日历版本|方向与张数|报价 × 乘数|权利金|每张股数 × 执行价|净交割股数 / 现金|末现金 / 股 / 张|给定股价 → 末损益|
|---|---|---|---:|---|---|---|---|
|US-C · us-opt-2 · USD|BUY CALL 1|100 × 100|-10000|100 × 1000|+100 / -100000|190000 / 100 / 0|900 → -20000，1100 → 0|
|US-P · us-opt-2 · USD|SELL PUT 3|125 × 37|+13875|75 × 1200|+75 / -90000|223875 / 75 / 0|1080 → 4875，1320 → 22875|
|HK-C · hk-opt-2 · HKD|BUY CALL 2|80 × 50|-8000|50 × 2000|+100 / -200000|92000 / 100 / 0|1800 → -28000，2200 → 12000|
|HK-P · hk-opt-2 · HKD|SELL PUT 3|120 × 40|+14400|60 × 1800|+60 / -108000|206400 / 60 / 0|1620 → 3600，1980 → 25200|

逐行期望和压力价格见 `fixtures/synthetic/option-lifecycle/expected.json`。压力损益为末现金减初始现金加末股数乘给定股价，不改变既定历史。调整 PUT 先指派两张，冲回后改为一张。资金不足按每一步检查，即使末余额可能为正也要隔离。单改乘数或交割物的敏感性只在纯算术层验证，改动固定条款的快照仍拒绝。

执行 `python -m pytest tests/option_lifecycle -vv -rs -p no:cacheprovider`，加 `-s` 查看逐行期望、实测、拒因和本线程其他后端调用数。再以完整仓库导出运行全套。观测只覆盖同步 Python 调用。跨模块恢复、交易账与持仓零增量须另行联测。回退先停用新增读取方和下游写入，冻结未决，保留原始证据，独立提交回退 PR。v1 与 market-v2 原件不变。
