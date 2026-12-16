# ADR 0003 · 合成市场与合约绑定

提案 2.0.0，基线 `c641a81466113d330cbef97fb0505a95acfc98db`。[ADR 0001](0001-simulator-contracts.md) 与 [ADR 0002](0002-option-preview.md) 继续约束全部 v1 路径。只允许本地独立实验、可信合成源、SIMULATOR/A、`live_enabled=false` 和 `allow_options=false`。禁止接入账户、券商、Paper 或生产。

## 决策与输入

旧事件只能表达 SYNTH、USD、整股买入，旧期权预览只识别通用 CALL。直接增补字段会破坏闭合结构和已有摘要。新建 [market-v2](../../contracts/market-v2/) 独立快照，描述一次合成时点的市场绑定。它没有签发、预留、派发、入账或交易能力。期权的意图、风险和回报槽位仅测试假设输入的引用，禁止创建交易对象。股票通过返回 CONTRACT_VALID，期权完整仍返回 OPTIONS_DISABLED。

- [rules.json](../../contracts/market-v2/rules.json) 是与样本分离的合成规则表，按本提交冻结。先从受信测试计划选择 contract_id 和 trace_id，测试计划在 [test_market_v2.py](../../tests/contracts/test_market_v2.py) 的 ROUTES。版本与合约键共同定位唯一条款，不能用来报对象、代码、余额或币种反查并补齐。整组规则的规范 SHA-256 必须等于 `bd72a3a792a459b1ae5465be61d453dba9f710107ca97ed48d58463bdc7e0b63`。缺项、漂移或未识别版本均停止。
- [snapshot.schema.json](../../contracts/market-v2/snapshot.schema.json) 定义闭合形状。拒绝重复键、扩展字段和非整数数值。独立规则核对是第二道必需检查。binding 按规范字节逐项匹配合约及日历版本，禁止在同一版本下替换时区、时段、交易场所、标的、价位、单位或条款。日历键为 calendar_id 与 calendar_version 的组合。
- Quote、Signal、OrderIntent、RiskDecision、ExecutionReport、Audit 六处必须各自携带相同的市场引用。stages 中每个值为 `SHA256({schema_version,environment,account_id,trace_id,contract_id,binding})`。摘要输入递归按 ASCII 键升序，无空白、无尾换行的 UTF-8 JSON，输出小写十六进制。接收端从独立规则和预期路由重算，对六处逐个验证。禁止在接收时填充缺失引用或沿用另一链的回报。
- 引用只绑定静态条款、域和追踪。as_of、side、price_minor、qty、lots 是可变查询输入，分别校验。引用不证明实际事件已发生、报价新鲜、业务载荷相同或获得授权。事件 ID、因果 ID、重启关联 ID、幂等键及原始成交别名继续按原事件版本独立保存。后续执行适配需单独绑定完整载荷和原始行情证据。

## 固定合成规则

以下仅为测试设定，不能外推到真实场所或其他日期。价格、行权价、权利金用整数分，每 100 分为 1 USD 或 1 HKD。数量、手数、价格为 1 至 999999999 的整数。价格须为对应档位的整数倍，数量为步长的整数倍且等于 lots × lot_size。股票每手换股，期权一手固定一张。拒绝碎股、四舍五入、隐式汇兑和单位猜测。

|市场、合成场所与品种|合约键与日历 ID / 版本|报价与最小档|数量步长 / 每手|普通日当地时间|半日市|
|---|---|---|---|---|---|
|US · SIM-US-EQ 股票|US-S · US-EQ / us-eq-2|USD/SHARE，1 分|1 股 / 1 股|09:30–16:00|09:30–13:00|
|US · SIM-US-OPT 期权|US-C、US-P · US-OPT / us-opt-2|USD/PREMIUM_UNIT，5 分|1 张 / 1 张|09:35–16:00|09:35–12:55|
|HK · SIM-HK-EQ 股票|HK-S · HK-EQ / hk-eq-2|HKD/SHARE，5 分|100 股 / 100 股|09:30–12:00、13:00–16:00|09:30–12:00|
|HK · SIM-HK-OPT 期权|HK-C、HK-P · HK-OPT / hk-opt-2|HKD/PREMIUM_UNIT，2 分|1 张 / 1 张|09:35–11:55、13:05–16:00|09:35–11:55|

所有时刻使用带 Z 的 UTC 毫秒，先校验实际日期。按各自 IANA 时区转换，区间含开不含收。美国使用 America/New_York，2026-03-06 与 03-09 分别取 UTC−05 和 UTC−04。香港使用 Asia/Hong_Kong，样例 UTC+08，不切换夏令时。四套日历各自列出 2026-03-06、09、20 普通日，03-10 半日和 03-11 全休。两套股票另有 01-05 普通日。未知日拒绝，不回退到股票、其他市场或上一日。行情可见性、跨段旧价和 5000 ms 过期检查留给行情与风控模块。

|合约与标的|条款及每股行权价|当地生效日|最后可交易区间上界 / 到期，均为 2026-03-20 当地时间|每张乘数 / 交割股数|
|---|---|---|---|---|
|US-C · US-S|标准 CALL，USD 10.00|2026-03-06|15:45 / 16:00|100 / 100|
|US-P · US-S|调整 PUT，USD 12.00|2026-03-09|15:45 / 16:00|37 / 75|
|HK-C · HK-S|标准 CALL，HKD 20.00|2026-03-06|15:30 / 16:00|50 / 50|
|HK-P · HK-S|调整 PUT，HKD 18.00|2026-03-09|15:30 / 16:00|40 / 60|

right 与 BUY/SELL 分开，方向只描述样例。权利金绝对额（分）为张数 × price_minor × multiplier。交割股数独立按张数 × deliverable.qty 计算。调整日从当地零时生效，仍须处于有效交易时段。截止点起拒绝，到期点起优先报 EXPIRED。禁止推算乘数、交割、行权或指派。标准和调整是独立合约，不模拟历史转换或现金篮子。

## 拒绝、复测与恢复

1. 先核账户域、版本、外部路由和固定规则。期权按受信路由检查乘数再检查交割物，双缺先报 OPTION_MULTIPLIER_INVALID。随后核其余结构、绑定、追踪、价位、数量、生效与截止、交易日及窗口。诊断仅供离线测试，不扩展 v1 的拒绝枚举。
2. [examples.json](../../contracts/market-v2/examples.json) 给出六份完整输入。[vectors.json](../../contracts/market-v2/vectors.json) 每行用 id 复查。route 指定外部预期，source 缺省取同名样本，omit 从独立规则副本移除指定路径。patch 按点分路径替换已有值，null 表示删除。expect 为预期首码。每例读取三次并核原件不变。隔离容器内执行 `python -m pytest tests/contracts/test_market_v2.py -q -s` 查看逐项对照，再跑 `python -m pytest tests/contracts -q` 复验 v1。
3. 未来适配器必须按显式版本分流，保留 v1 原字节与摘要，不得把 HKD、PUT 或 v2 投影降级送入旧入口。须先有独立行情、可信时钟、风险与网关契约、账本币种适配、重放和故障验收。未通过前停止于只读投影。交易权限变更另行审批。

下图为股票后续集成的恢复约束。此增量只校验市场引用，未实现图中的交易事务。

```mermaid
sequenceDiagram
    participant D as 行情与信号
    participant R as 风控与订单
    participant G as 本地模拟器
    participant L as 账本与审计
    D->>R: Quote / Signal / OrderIntent
    R->>R: T1 同锁保存 RiskDecision 与放行预留
    Note over R: H2 恢复重扫，回执与待办错绑即冻结
    R->>G: T2 持久尝试后仅提交一次
    Note over R,G: 超时或断线只查询，不重发
    G-->>R: ExecutionReport 与权威成交
    R->>L: T4 原始别名去重，分币种记账
    Note over R,L: 崩溃后重读同一批分录，差异冻结对账
```

回退先停用新读取方，保留快照、规则、拒绝及审计历史，经非作者复核在独立 PR 中撤回增量。v1 读者、拒绝顺序、开关及已有幂等状态不变。
