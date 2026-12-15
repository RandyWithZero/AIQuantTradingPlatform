# ADR 0001 · 单账户模拟事件与提交边界

修订草案 0.4，尝试绑定 v1、对账证明 v2，事件版本候选为 `1.0.0`。范围仅限合成样本。独立复核、故障注入及网络隔离证据仍缺，禁止将本提案当作启动交易组件的授权。

## 边界和责任

| 边界 | 允许 | 拒绝或冻结 |
|---|---|---|
| 实例 | 显式绑定 `SIMULATOR/A`、本地合成源、进程内模拟网关 | 缺配置、其他账户、PAPER、LIVE、外部 SDK 及凭证。启动、重启和恢复均保持 `live_enabled=false`、`allow_options=false` |
| 访问 | 从可信会话取得角色和范围，入口、读查询、授权、回调、账本分别核验 | 缺身份或来源、越权查询、跨域引用均拒绝，无对象存在性提示。研究与策略只能产出数据，文本无权改策略、权限或发单 |
| 状态 | 每次独立实验使用独立库、队列、日志、缓存与身份，同例重启复用持久状态 | 所有主外键、锁、去重键、查询和审计索引带 N = (environment, account_id)。不按端口推断，不向其他域回退 |
| 新风险 | 仅 SYNTH、STOCK、BUY、LIMIT、DAY、整股、USD、零费用、可用现金足额 | 未知健康、持仓、时间、权限、对账、风控或停机开关均阻断。接收已有订单的回报与对账独立于新风险开关 |

策略提供 Signal。订单协调器显式把 TradeIntent 投影为 OrderIntent，绑定原 UUID、运行版本、证据、信号、作用域、到期时间、数量和限价。拒绝未支持的止损等参数，禁止静默丢字段或补授权。风控拥有决策和预留规则，存储层维护约束和事务，订单协调器持有租约并串联恢复，本地网关拥有权威订单及成交记录，账本负责成交去重、分录和审计。入口不能绕过任一边界。

## 事件字典

规范文件为 [events.schema.json](../../contracts/v1/events.schema.json)。先拒绝重复 JSON 键和未声明字段，再做结构和业务校验。公共信封限定 schema_version、event_type、N、payload 和以下标识。

- event_id 标识不可变事件，原报文重投保持不变。trace_id 串联一次调用链，correlation_id 跨重启关联整个业务流程。causation_id 引用直接上游事件，根 Signal 为 null，意图指向信号，决策指向意图，网关回报指向放行决策，原始回调 ID 另存审计。业务键独立于追踪 ID。
- 内部身份为小写 UUIDv4。occurred_at 是源事件时间，recorded_at 是首次持久接收时间。所有时刻采用 UTC 毫秒和 Z 后缀，源时区 UTC，校验实际日历和先后关系。source_sequence 为正整数十进制字符串，最多 18 位，按数值比较，不能替代成交 ID。
- 正数量为最多 9 位整数字符串，单位 SHARE。价格为 USD/股，正值，整数部分至多 9 位，固定两位小数。预留及上限为 USD，整数部分至多 18 位，两位小数。fee 固定为 "0.00"。拒绝浮点数、指数、符号、冗余前导零、隐式舍入和单位转换。账务使用精确十进制，溢出则冻结并对账。

| 类型 | 幂等和绑定 | 业务约束 |
|---|---|---|
| Signal | N + signal_id，绑定 strategy_run_id、strategy_version、evidence_snapshot、source_data_hash | as_of ≤ evaluated_at，target_qty 是目标持仓。结合持仓及未成交量求增量，不直接发单 |
| OrderIntent | N + idempotency_key 及 N + intent_id 双唯一，client_order_ref 固定等于 intent_id | qty 是正增量。信号、策略、证据、品种均须与父事件一致。重算 intent_hash，不信任来值 |
| RiskDecision | N + decision_id 不可变，关联 intent_id、intent_hash、policy_version、policy_hash、snapshot_id | 仅 allowed=true 可有一次性 authorization_id、reservation_id。max_qty=qty，max_notional=reserved_amount=qty×limit_price。拒绝必须有原因且无预留，禁止复用旧决定 |
| ExecutionReport | N + source + report_id 识别报文，N + source + execution_id 识别成交 | STATUS 只改变可证实状态，FILL 为单笔增量。CORRECTION 引用原成交并独立去重，详见[恢复协议](../architecture/simulator-recovery.md) |

规范摘要使用小写 SHA-256。输入限 ASCII 键和值、布尔和整数配置，JSON 对象递归按键升序、无空白、UTF-8、无尾换行。intent_hash 覆盖 `{account_id,environment,payload}`，仅移除 payload.intent_hash，保留原意图身份、幂等键、版本化策略、证据与到期时间。排除信封重试时间和跟踪信息。policy_hash 和 source_data_hash 分别覆盖完整的 policy.json 与 quote.json 对象。示例策略只是时间和范围参数，不能单独提供有效授权。摘要用于一致性核对，不授予权限。

## 校验顺序与失败语义

第一项失败给出主码，内部按顺序记录其他可安全判定的原因。未能识别合法意图时仅写拒绝审计，不虚构 RiskDecision。可信回报即使过期也要进入去重或隔离流程。

1. 检查环境、账户、身份、来源和授权范围。依次为 ENVIRONMENT_MISMATCH、ACCOUNT_MISMATCH、FORBIDDEN、SOURCE_UNTRUSTED、AUTH_SCOPE_MISMATCH。外部越权查询统一返回 FORBIDDEN。危险启动参数返回 CONFIG_UNSAFE。
2. 检查版本、单位/币种、结构、摘要和引用。依次为 VERSION_UNSUPPORTED、UNIT_INVALID、CURRENCY_MISMATCH、SCHEMA_INVALID、HASH_MISMATCH、REFERENCE_MISMATCH。期权按 [ADR 0002](0002-option-preview.md) 专用路径检查。已授权的同键重放先比对规范内容，同内容返回原身份与现态，异内容 INTENT_CONFLICT。重复请求无权刷新授权。
3. 产品开关通过后，按顺序检查 KILL_SWITCH、ACCOUNT_FROZEN、CLOCK_UNTRUSTED、HEALTH_UNKNOWN、POSITIONS_STALE、ENTITLEMENT_MISSING、QUOTE_DELAYED、QUOTE_FUTURE、QUOTE_STALE、AUTH_EXPIRED、POLICY_MISMATCH、LIMIT_EXCEEDED。其余缺失或不确定的风险输入为 RISK_UNKNOWN。未获明确放行一律拒绝。
4. 合成时钟冻结于 2026-01-05T14:30:00.000Z，可控推进。估计时钟误差必须为零。行情和权威持仓分别要求 0 ≤ age_ms < 5000。行情年龄 4999 仅通过时效校验，5000 和 5001 拒绝。持仓未来或缺失也拒绝。必须满足 evaluated_at ≤ now < min(意图、决定、授权到期时刻)，决定不晚于意图或授权失效。入口检查已有时限，生成决定及派发前复查全部条件，等于到期即拒绝。持仓窗口与时钟要求仅为待审合成策略。

## 谁能签发和消费授权

可信会话提供角色和操作范围。受控配置另行提供 N、策略运行与版本、有效时段、市场、品种、方向、订单类型、权限、限额、撤销版本。合约映射、最小价位、行情授权须有独立来源。缺少任一项则阻断新增风险。合成正例只预设这些条件已满足，不能由 SYNTH、报价或政策样本推导。拒绝决定与放行决定可能有相同的意图、政策摘要和到期日，四项匹配不能证明签发。

T1 锁内按稳定订单去重汇总持仓、在途、未成交和 UNKNOWN，预留只扣一次。风控验证可用资金、授权、行情、时段、价差、额度、集中度、日亏损、回撤、频率与停机状态。任一未知敞口不得当作零。仅可信风控签发的不可变放行记录可产生授权。分别核决定事件 ID 与 decision_id、放行值、因果、评估快照及完整政策、意图和金额。签发者、授权 ID、独立生效及到期、撤销状态、风险版本、消费归属均从可信记录取得。预留 ID 唯一绑定原单及其币种。拒绝、未签发、跨域、过期、摘要或金额不符均禁止进入 READY。

T2 按[恢复协议](../architecture/simulator-recovery.md)消费，临调用和 H3 分别验证。每次撤权、停机、断线、会话或风险条件失效均在同一栅栏推进单调版本，恢复不得回退版本。时钟满足 max(授权生效, evaluated_at) ≤ now < min(意图、决定、授权、租约到期)，且决定到期不晚于意图和授权到期。拒绝或撤销只影响新增风险，独立鉴权的查询、撤单、迟到回报和对账通道保持可用。执行器不得改写已有 RiskDecision 或把派发错误追加到其枚举中。

## 演进与撤回

只接受已登记的精确版本。未知版本的命令拒绝，回报保存脱敏原文、摘要和版本并隔离。修订号只修文档或等价约束，新增可选字段需次版本并先部署双读和显式适配器。字段删除、单位、精度、枚举语义、拒绝优先级和摘要算法改变升主版本。升级前在独立副本回放新旧向量，比较身份、摘要、分录及拒绝差异。先读后写，禁止双派发，跨版本保留同一业务唯一键及原文。

撤回时停止新风险及新版本写入，排空或隔离未识别事件，对账 UNKNOWN 与在途预留，再切回能读历史的版本。无法无损降级就保持只读冻结。保留已消费授权、审计、去重历史及账本，仅以补偿事件纠错。当前未发布草案可直接撤回，已提交代码用独立回退提交。

0.4 沿用未发布的 1.0.0 事件结构、精度、摘要和业务键。独立版本的内部尝试、终局、别名、投递及水位证明不能由旧投影推断。旧尝试只对账，历史别名仅可据可信投递和审计重建，有歧义则冻结。迁移先验证新读者同时识别旧数据与缺证状态，再单切写者。回退保留原始 inbox、封存、栅栏、已消费授权、别名、水位、预留和账审历史。旧版无法强制这些约束则保持只读，不恢复旧派发路径。

### 对账证明 v2 的兼容边界

内部读者必须识别快照身份、清单摘要、规范业务摘要、连续日志前缀摘要、逐位置记录和各投影水位。证明 v1 只有整包摘要和水位，不能据此确认历史。先部署能辨别新旧证明的读者，保持旧记录只读，用原始提交日志、清单和争议审计逐项回放验证再写 v2。禁止用待验的当前快照回填既往证据。缺失、冲突、世代无法接续或读者不认识 v2 时，保持 HOLD，禁止释放、补账和新增风险。

版本变更不修改外部四类事件、规范意图摘要或跨版本 K/I/R/E/M/X 键。回退前停写核账，保留快照绑定、前缀、读屏障、终局、争议状态、已消费授权和唯一释放记录。旧读者不能无损维护这些条件时仅可读取隔离副本。
