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

## 只读原件与事件索引 1.0.0

`backend.options.lifecycle.index` 只读上面四条历史及原始持仓文件，沿用同一个
`ctx`。入口每次先核对模拟域和权限，再按指定路由读取固定文件、核对原字节 SHA-256
并执行完整的 `replay`。缺件报 `ORIGINAL_MISSING`，包括换行在内的任何字节变化均报
`ORIGINAL_MISMATCH`。只读日志或独立试算可取相同原件，试算方须自行核算。

```python
from backend.options.lifecycle.index import read_index, verify_pages

source = read_index(route="HK-P", context=ctx)
positions = json.loads(source.positions_raw)
history = json.loads(source.history_raw)
record = json.loads(source.index_raw)
for raw in source.pages:
    page = json.loads(raw)
    assert record["events"][page["ordinal"] - 1]["event"] == page["event"]
    assert positions[page["route"]]["contract_id"] == page["contract_id"]
    assert history["events"][page["ordinal"] - 1] == page["event"]

# 按独立日志重读的顺序传入各页，包括恢复时重投的已存前缀。
checked = verify_pages(source.pages[:5] + source.pages, route="HK-P", context=ctx)
assert checked.projection.rows == source.projection.rows
```

- `positions_raw`、`history_raw` 保留原文件字节。`index_raw` 是 simulator-handoff 静态索引中该路由对应的规范 JSON 字节串，含 `path`、`file_sha256`、`plan_sha256`、完整 `header` 和逐条的 `events`。只从原件导出，不读取预期表。
- 每个 `pages` 元素是附有独立绑定信息的 ASCII JSON 字节串，键排序、无空白或尾换行。原件路径和摘要为 `position_file`、`position_file_sha256`、`path`、`file_sha256`。两处 JSON Pointer 分别为 `position_pointer` 和 `pointer`。规范持仓和计划摘要分别为 `position_sha256` 和 `plan_sha256`，沿用原算法。
- `evidence_version` 为 1.0.0，`schema_version` 为 2.0.0，`format` 为 option-history-1。页内保留来源、模拟域、路由、市场、品种、场所、合约、币种、日历和 trace。每条历史独立编号，`ordinal` 从 1 起，`count` 为总页数。原事件放在 `event`，保留 `id`、`kind`、`qty`、生效时间 `at` 和原有的 `target`，不补引用。投影按相同序号和 ID 逐行核对，只有原件和页可供恢复。禁止将投影余额、trace 或计划摘要用作授权或单独判重。
- `verify_pages` 从头比对全量日志。已核页的逐字节重复可出现在任意后续位置，含终态后。未来页提前到达报 `SEQUENCE_INVALID`，尾部短缺报 `PAGE_MISSING`。错版、错路由、同 ID 改文及残损页分别报 `VERSION_INVALID`、`ROUTE_MISMATCH`、`EVENT_CONFLICT`、`PAGE_INVALID`。首错抛出 `PageRejected`，保留去重后的已核页 `prefix`、对照原页 `expected` 和来件 `incoming`。调用方保存原日志，隔离冲突，补证后从头复核。没有执行器、持久化游标或部分试算输出。
- 两地 CALL 各 4 页，PUT 各 9 页。PUT 第 5 页冲回第 4 页，第 6 页重新指派一张，三页都要保留。原 OMS 的 offline-history-1 仅含两条 PUT 历史，各 5 项。原 Core 的 OFFLINE_SAMPLE 为独立试算，HK-C 单张 50 股后冲回。两者均不得拼入本索引。此处 HK-C 第 4 页仍为两张共 100 股。

运行 `python -m pytest tests/option_lifecycle/test_event_index.py -vv -s -p no:cacheprovider`，
`STEP` 依次列出页面、原基准和本次试算。完整性核验不覆盖日志持久化、独立账务复算或跨进程交易零增量。
