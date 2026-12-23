# QA-02 · 四行合成验收

仅适用 ADR 0003、[ADR 0004](../../../adr/0004-simulator-handoff.md)、market-v2 2.0.0、simulator-handoff 1.0.0、策略 run/v2、raw-v1 的固定合成日。SIMULATOR/A，两个开关均为 false。经济量以原币分和股记录。判据分别见 [美股](us-stock.md)、[港股](hk-stock.md)、[美国期权](us-option.md)、[香港期权](hk-option.md)。本组测试检查已具备的能力及缺证时的拒绝行为。送审和合入后均须单独记录逐例结果。

## 复测入口

按 [隔离运行说明](../../../operations/simulator/README.md) 导出完整的受审提交，包含 fixtures 和合成测试，使用同提交 Compose、只读断网 runner data、锁定依赖和新建的临时 PostgreSQL。全套另需 Core 的离线包。以下是容器内命令，各用独立空库。环境不符时出现的 skip 一律记 NOT RUN。

```sh
python -m pytest tests/acceptance/simulator -vv -s -rs -p no:cacheprovider --tb=short --junitxml=/tmp/result.xml
python -m pytest -q -rs -p no:cacheprovider --tb=short --junitxml=/tmp/result.xml
```

输入根目录为 `tests/acceptance/simulator/markets/`。从 `contracts/market-v2/examples.json` 和 `tests/data/market_quotes.json` 的 books 构造六份 Q 行情。按 `quotes.tsv` 的 base 套用 JSON 合并补丁，逐份核对原字节摘要，再向 route 指定的行情和风险入口提交。时段、错绑和金额的期望均在调用前固定。通过 `QA02` 后的用例标识查找日志。

## 股票同单验证

`test_handover.py` 使用同一账户的两份原单，FULL、LOST、CANCEL 分别建库。每组先固定两笔成交号并完成两单提交。核对 `binding.tsv`、六阶段引用及四个摘要，按 `balances.tsv` 独立核对 24 个检查点。日志以 `CHAIN <ID>` 为前缀。

|记录|判据|
|---|---|
|INTAKE、T1、RACE、T2|三投只创建一次，回执和待办同事务。查 ONCE 事务号、签发、租约及消费归属。双消费者只允许一方提交，CALL 与 H3 授权相同|
|RECONNECT、H7|丢 ACK 时断线保留，原源重连回放 2、1、2。取查询前后源头摘要、接受位置 7、撮合位置 8、原事件与新屏障。验七流及终页摘要、ticket、映射和成交号|
|T4、BOOKED、FINAL|先留收件与接受原件，再由另一连接恢复。按事务号核分录、审计、持仓、资金和游标。原投、原件重复及换事件号再投只记一批。按币种分别核对借贷、现金、股数、占用和可用额|
|STATUS、RELEASE、SNAPSHOT_REPLAY|单独撤销终态不释放。两市核清后按港、美顺序各释放一次，重读切面无增量|
|DENY|入口及临调用分别注入错误行情或撤权。查签发层首码及实际源计数，不能新增调用、接受、成交或释放|

另跑 `python -m pytest tests/core_markets/test_booking.py tests/core_markets/test_booking_guards.py tests/oms/test_handoff.py tests/core_markets/test_prefix.py -vv -s -rs -p no:cacheprovider --tb=short --junitxml=/tmp/result.xml`。按用例名查双向 X1 上游分叉、额外消费、逆序释放、差一分、缺页、超时及提交中断。分叉是故障注入，正常源拒绝复用 X1。

## 原版对照

- `test_raw_gateway_boundary` 在合成计划内执行。风控 ENTRY 三投，OMS 分别创建、重放、重放，双消费者竞争。OMS 的原始 Approval 来自单独的测试计划，MarketGate 仅返回 Audit 及内存预留。测试驱动器核 T2 已提交的尝试、消费、原单、租约及 CALL，执行 H3 检查，再用模拟 Grant 驱动网关一次。此处没有跨模块原子签发保证。拒单另测 SIM_REJECT。
- `join.tsv` 和 `join/` 在撮合前固定六个不同的成交号。查日志中原始事件十六进制、摘要、ticket、状态和审计。丢 ACK 后仅在原实例重连和读取，核对 2、1、2 回放。原始响应无法满足 `backend/oms/proof.py` 的 Acceptance 及七流新屏障，单测要求冻结 UNKNOWN、全额保留，无 mapping、confirmation、fill 或 release。直接将原 ACK 作为 Core 接受凭据的负例须冻结 ACCEPTANCE_MISMATCH。
- `test_independent_oms_source` 单独使用 OMS 实验源验证七流、缺页、早报、断点和错源。`test_cash.py` 单独使用 Core 预先接受的两单，在同账核原件重投、换别名、重复成交、差一分、撤销切面和写进程退出。两者均不可替代实际交接。两份 X1 原件缺证应报 MISSING_ACCEPTANCE。另用两份独立受信计划投影，双向均须先记一次、重复两次，再冻结 EXECUTION_CONFLICT。
- 原版对照保持原预期。禁止将运行号替换为固定 O-/T-，禁止用回调补造凭据。

## 期权证据边界

`test_offline.py` 分开核 `fixtures/synthetic/option-lifecycle/` 全历史、`fixtures/synthetic/oms/history.json` PUT 静态日志和 `tests/core_markets/trials.json` 试算。变体和事件先核对应的 inputs.tsv 摘要。逐行见 `vega.tsv`、`oms.tsv`、`core.tsv`。原版单线程观察、独立空库和收据复算继续作为对照。

`test_continuity.py` 将 V 的 26 个原始事件逐页送入无执行器的 Relay 日志。子进程提交第 3 页后退出，另一进程重读。每个前缀由 Core 复算并逐行核对独立表。两轮逆序重放在工作线程执行。错序、错版、异载和错目标均须停止推进。查 PREFIX 原件摘要、CLOCK 左边界与等号。

`observer.py` 对照已完成两笔部分成交的非空账户。查 Z0 的输入摘要、`audit/合约/检查点`、前后 17 量、18 个账务写计数、OMS 快照和调用事件。主线程、新线程及显式子进程共用追加日志。独立数据库触发器与非事务序列计入回滚前写入。CONTROL、CHILD_CONTROL 在独立账户上检验观测能力。范围限受测模拟入口和测试实际创建的进程，未覆盖外部服务。

八次可信错投各留一次拒收。MIMIC 只准一份拒绝收据，旧账重读时另记 restore 复算。新账 BACKLOG 保留后一条真实模拟切面且重连仍冻结。离线投影、收件和拒收审计与交易写入分列。对照 `contracts/simulator-handoff/coverage.json` 核四合约各八个检查点。观测缺项记 UNKNOWN 并阻塞，实测违规记 FAIL。

## 交付记录

每版单列 194 项输入索引，含组合步骤和双向 X1。送审用完整 HEAD、审查人、镜像、命令、退出码和日志摘要，合入后另核合并提交、远端 main、文件及同一批向量。准确版本和结论留在对应交付记录，代码内不自签。未运行的版本记 NOT RUN。

若发现版本漂移、重投重复入账或缺证放行，停止新增和消费，保留原始事件、审计、未决预留及尝试。测试增量可经独立评审另提回退 PR，无共享迁移。Paper、实盘、生产与真实行权均未运行。

### 旧 OMS 与 Core 的全程观测

`test_offline.py` 的 58 个用例另开两套旧表，含每市场 27 个输入 ID 及四个 UNITS 对照。每例在初读前向实际使用的两套表安装行触发器，每张表有独立的非事务序列。写入后即使撤销或回滚仍会推进，清表也计数。查同一条 Z0 的 `before.legacy`、`after.legacy` 和 `legacy_allowed`。以下限额均须精确相等，缺表、缺计数或额外写入即失败。

|表|正常预览、试算及恢复|可信错投|MIMIC|
|---|---:|---:|---:|
|oms_fact、oms_control、oms_audit 各表|0|0|0|
|offline_rejection|0|1|0|
|core_delivery、core_receipt 各表|0|0|1|
|core_account|0|0|2|

可信错投只留拒收记录。MIMIC 一次入队、一次冻结推进，保留原件和唯一拒绝收据，冻结重读不能写入。查 `LEGACY_CONTROL` 的独立正控，OMS 从另一连接回滚尝试、控制行及审计，Core 回滚拒收与冻结后再合法冻结。两例均要求识别额外写入，不计入 194 个输入。
