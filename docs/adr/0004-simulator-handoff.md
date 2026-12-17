# ADR 0004 · 模拟原单交接和只读期权证据

提案 `simulator-handoff` 1.0.0，基线 `753437a0da2040c0c351c25d71cf9a35fb759ef7`。沿用 [ADR 0001](0001-simulator-contracts.md)、[0002](0002-option-preview.md) 和 [0003](0003-market-snapshots.md)。仅限本地合成 SIMULATOR/A，`live_enabled=false`、`allow_options=false`。重启和恢复同样受限。未知域、账户、原件、权属或代次时停写冻结，保全最小复现交架构负责人裁定。禁止 Paper、外部订单接口、生产凭据与部署。

## 版本与关联

证据独立存放，不向旧报文注入字段。N 为环境与账户。v1 事件 1.0.0 使用 UTC 毫秒、SHARE 正整数字符串、USD 两位十进制字符串，费用 0.00。保留原字节、业务键、拒绝顺序与重放行为。

|事件|N 内的业务键|原件和因果关系|
|---|---|---|
|Signal|signal_id|strategy_run_id、strategy_version、evidence_snapshot 和 source_data_hash，目标股数，根事件|
|OrderIntent|idempotency_key 和 intent_id 分别唯一|指向信号，client_order_ref 等于 intent_id，增量股数和限价，保留 intent_hash|
|RiskDecision|decision_id|指向意图，绑定策略快照、授权、预留和金额，拒绝无授权|
|ExecutionReport|source 与 report_id，成交另用 source 与 execution_id|指向决定，原回调另存，按单笔增量，状态无经济量|

每个已存在的事件保留 event_id、trace_id、correlation_id、causation_id，分别用于事件身份、链路、跨重启关联、直接父事件。组合样例仅有 run/v2、raw-v1 和合成报价，缺 Signal 时不补造。market-v2 2.0.0 的六处同引用仅绑定静态市场。不得回灌 v1。每个证据条目携带版本、N、市场、品种、合约、场所、日历 ID 与版本、trace_id、来源位置和原始字节 SHA-256。派生记录另存所引用的原件位置及摘要。保留源时钟、接收、可见和操作时钟，均为带 Z 的 UTC 毫秒。

## 股票输入与证据

[输入索引](../../contracts/simulator-handoff/inputs.json) 固定两份 stock 原件、六份 join 计划、两份独立 X1 回报的文件摘要。stock 中 quote_file 和计划引用是原始输入定位信息。可从 oms_request.quote 的 UTF-8 字节直接复算行情，保留空白，不加行尾。其余三个 SHA-256 使用 UTF-8 紧凑 JSON，对象递归按 ASCII 键排序，数组保序，无行尾，输出小写十六进制。禁止重复键、猜测缺项和以一个摘要替换另一个。

|摘要|原像|
|---|---|
|quote_sha256|完整原行情字节，含六引用、行情元数据和时点|
|risk_sha256|risk_digest_input，按 key、intent_id、run、v2、expires_at、请求声明的行情摘要、独立重算的行情摘要排列|
|oms_sha256|完整 oms_request，含原行情字符串、N、route、双键、到期、LIMIT 和 DAY|
|gateway_order_sha256|sim02_order_digest_input，含 N、BUY_LIMIT_DAY、ref、route、raw 的摘要、qty、lots、price_minor。join 中名为 order_sha256|

只收 BUY LIMIT DAY 零费股票。US-S 为 USD 分每股，1 股一手。HK-S 为 HKD 分每股，100 股一手。各币现金独立，禁止换汇合计。FULL、LOST、CANCEL 各自空库和新源，每组两单共享 N、LOCAL_SIM、额度和账本，各有时钟和受信的原实例、世代、原引用，可分订单日志。SIM-02 原文保留，逻辑源由入口独立绑定。撮合前固定六个 execution_id。计划、D/A/R 标签、trace、回调、测试输出均不能签发、补证或代替业务键。运行原件另存，禁止覆盖计划。

## 交接和恢复顺序

```mermaid
sequenceDiagram
    participant S as Shield
    participant R as Relay
    participant B as Bridge
    participant C as Core
    S->>R: 独立签发原件及四摘要
    R->>R: T1 决定、预留、outbox、审计
    R->>R: 收件和 work 提交后 ACK
    R->>R: T2 唯一消费和尝试
    R->>B: 原胜者 CALL
    B->>B: H3 锁内复核、接受、映射和日志
    alt 断线或丢 ACK
        R->>B: UNKNOWN 只查原实例原引用
    end
    B-->>R: Acceptance、原始成交、H7 新屏障与七流
    R->>C: 已提交映射、成交、确认和证明位置
    C->>C: 持久收件、独立复读、T4 提交后确认
    C->>C: 独立全账终态核清后只释放一次
```

1. Shield 核原行情、完整请求、持仓、策略、时钟、权限、健康和最新风险版本。受信读者提供等价于 `backend/oms/market.py` 的不可变 Approval 和独立 Observation。每笔签发保留 decision_id、authorization_id、reservation_id、四摘要、限额、币种、有效期、版本及代次。Relay 在账户锁内执行 T1，限价乘数量预留一次，内存、订单和账本投影共享一个经济来源。双键和载荷均同才重读原结果，两次重放不新增。单键碰撞或改载荷拒绝。
2. T2 双消费者仅一方在同事务写消费和尝试。每个成功交接的签发恰对应一个 attempt_id，consumed_by 必须相等。T2、CALL、H3 都重读原签发、当前状态、租约及终局空证。CALL、H3 还须确证消费提交，核 ticket、Grant、Review、原实例、世代和原引用。拒绝、过期或撤权不得提交。H3 guard 在接受锁内恰执行一次，接受、原单映射和日志同一串行化边界。
3. 本地提交不明先重读同库。源端不明只查原单，禁止重发、换键或释放。错源零读，换租不延长时限，原 claimed_at 起满 30000 ms 仍缺证转 NEEDS_REVIEW。LOST 按 2、1、2 回放。ACK 序号 1 与日志位置独立。以权威源 `Acceptance(ticket, order_id, position)` 核前六个空 MARKER 和位置 7 的 ACCEPTED，order_id 为原 Grant 摘要。禁止改标 ACK、事后插入记录或拿 O-/T- 夹具替代。
4. 每次 H7 在同锁读前后 head 和连续前缀，恰追加一个新 BARRIER。即使本地回滚也不得复用。按最早提示和首个覆盖屏障核 MATCH，后到撮合不得追认早报。依次核 outcomes、orders、fills、corrections、positions、balances、unsettled 的全部页、索引、终页（含空流）、manifest 摘要及当前源独立读本。少页、错绑、早报或前缀漂移均冻结。逐单证明只覆盖原单，不能替代全账切面。
5. Core 独立重读签发、消费、尝试、接受、映射、成交和 H7 确认。缺接受报 MISSING_ACCEPTANCE，误用 ACK 报 ACCEPTANCE_MISMATCH。仅在证据齐时按 N、逻辑源、execution_id 判重，禁止追加市场、路由或实例。原报文、同文重投和换 event_id/report_id 的同经济成交只记一批。独立 #14 原件各有 X1，仅取成交号、量、价、序号做冲突对照，另需各自独立证明。两种先后次序第二笔均 EXECUTION_CONFLICT，冻结保留首账。T4 回执、分录、审计、游标同事务，不明先重读。
6. 现金只扣成交增量，余股仍按限价占用。FULL 余 90000 美分和 600000 港分。LOST 与撤中成交用 4 × 999 和 100 × 1995，余 96004 和 800500，保留 6000 和 200000。995 旧样例差 16 美分。状态不释放。CANCEL 独立核双方成交、双币现金、持股和预留的全账终态切面，先港后美各释放一次。

### 静态比较的独立输入

- 两笔签发分别从冻结的股票请求和独立的测试引用表确定。每组必须完整匹配两条不同的关联记录。签发、授权、预留、尝试、消费、Grant 和 Review 引用均须存在且非空。即便源与读本相同，缺字段、同时置空或替换后重算摘要也要冻结。
- 测试先固定每个实验的查询前日志，首次查询取该原件，重试显式传入上一次独立保存的前缀。禁止从查询后的记录删除末条倒推前缀。静态样例使用固定恢复修订号 3，每次查询只追加一个该版本的新屏障。同一已提交证明的投递重放无需新查询。运行中仍须从原源同锁读 head，测试值不能证明锁或时序。
- 位置 7 的 order_id 独立匹配该单 Grant 引用，位置 8 的 MATCH 按冻结原件核验。六份计划逐笔核来源域、双键、四摘要、市场、追踪与成交内容。X1 仅接受由各自原件取出的成交号、量、价、序号和受信路由。独立按原快照及成交增量复算七流，逐页核首索引 0、终止标记、当前前缀、内容及 manifest。源和副本同时缺证或错绑时，保持原判重表不变。终态切面缺路由时返回 FROZEN 并保留已释放前缀。
- 差时反例从原 claimed_at 算起。CALL 晚 100 ms，20 秒换租，领取后 29999 ms 仍可查原引用，30000、30099、30100 ms 均须转人工停查。该例只规定时限，OMS 实际恢复须独立验证。

## 期权索引与未知观测

[离线索引](../../contracts/simulator-handoff/history-index.json) 使用四份 #13 option-history-1 原件。按 path 和文件 SHA-256 取原字节，plan_sha256 绑定规范整份历史，position_sha256 绑定同路由 market-v2 完整快照。header 绑定合约、币种和日历，ordinal 从 1 开始，pointer 按零基数组定位。保留原 id、kind、at、qty 及存在的 target，不为没有引用的事件补值。数量为张，报价为原币分每权利金单位，行权价为原币分每股。每张乘数和交割股数独立。历史行权和指派仅为样本，不生成执行对象。

Vega 提供只读原件，Relay 在无执行器日志重读同版前缀，Core 从同版原件独立逐步试算。相同事件重读不增量，冲突隔离，错版、错序、缺页停在已核前缀。保留 #17 offline-history-1 仅 PUT 和 #16 OFFLINE_SAMPLE 独立试算，禁止跨版续接或按净额配平。

[覆盖表](../../contracts/simulator-handoff/coverage.json) 定义四合约各八检查点和十七个量，包含两次回放。每个输入都须有独立审计、前后快照、贯穿线程、进程、重启和回滚的单调调用及写入计数。尝试与实际接受分列，离线投影、拒收审计和交易写入分开。MIMIC 要求恰一次股票拒绝审核、冻结且账不动。隔离正控只改变观测样本，须识别写后撤销。未执行为 NOT RUN，缺覆盖为 UNKNOWN，可见违规优先。禁止用期末净零、单线程或空库代替全程观测。

静态审计引用严格使用 `audit/<route>/<checkpoint>`，route 取四合约索引键，checkpoint 取覆盖表中的原值。逐格比较须由调用方独立指定预期路由和检查点，错格、空白、额外路径或非字符串均视为缺证。单独解析合法地址只能确认它属于此表。真实联测还须由独立审计读者核原输入、运行、原件位置和摘要。每个量的观测槽依次为前值、后值、尝试增量和写入增量，严格使用整数，计数非负。两个有效前后值不同、已知尝试或写入增量为正，任一条件成立即 NONZERO，即使同组其他槽、覆盖域或审计引用缺失。未见违规但证据不全为 UNKNOWN。只有全部证据完整且无变化的静态样例才可标 STATIC_ZERO。

## 复验和回退

在指定隔离 Docker 中完整导出提交，含 fixtures 和离线 Core 测试依赖。每轮新库运行 `python -m pytest tests/contracts -vv -rs -p no:cacheprovider` 和 `python -m pytest -q -rs -p no:cacheprovider`。静态样例只比较关系及投影，记录位置为不具签发能力的测试符号。不能证明运行时锁、来源真实性、全程零增量或四行联测。版本或来源变化须重审。

回退先停新写与消费，冻结未决，保留原件、签发、消费、尝试、预留、游标、拒收及审计。由非作者复核独立回退 PR，仅撤本增量，不回写旧版或改变开关。
