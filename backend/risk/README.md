# RISK-01 · v1 本地风控接口

只接受 SIMULATOR/A、SYNTH 股票整股 BUY LIMIT DAY、USD、零费用。保持 live_enabled=false 和 allow_options=false。没有网络、数据库、策略修改、网关、账本或预留释放入口。

## 可信输入

调用方从已鉴权的进程内适配器提供 `model.Inputs`。报文只接收原始 UTF-8 JSON 字节。禁止从请求、研究文本、回执或历史决定构造会话、授权、资产或锁证据。缺失记录不能填空集合、默认成功或重建摘要。可信适配器、持久化和事务接线待实现。合成构造见 `tests/risk/conftest.py`。

- Session 显式限定主体、操作、角色和 OPT-01 Context。受控 Mandate 另给策略运行和版本、品种、方向、类型、时段、价位、政策摘要、限额和单调风险版本。撤权、断线、换会话或停机等失效时由栅栏推进版本，恢复不得回退。策略关闭、撤权在风险决定中分别映射 POLICY_MISMATCH、AUTH_EXPIRED。
- 原 Signal 和原报价证据核 v1 摘要。样例 14:29:59 是信号证据。当前买卖盘须另从 DATA-01 取得唯一可见的原始报价，按 screen 核验。正例在 14:30:00 取开盘报价，S15 推进至 14:30:06 后注入年龄，开盘前的报价直接用于交易仍拒绝。仅使用既有 US-fixture-v1 样例日，不推断其他市场。
- Portfolio 为同一锁内完整的单品种现金组合。cash_cents 是扣预留前的 USD 现金，recent_orders 为过去一分钟其他订单数。按原单 ID 和预留 ID 双向核对，完全相同的投影只计一次。缺项、冲突、UNKNOWN 和总预留不一致均阻断。复核时必须找到本单足额原预留，替换该行重算，避免二次扣减。持仓加全部剩余买量必须等于信号目标。
- 测试限额仅为合成输入。订单按限价预留，已有股票按卖一价计敞口，买单按限价与卖一价较高者计敞口。集中度以现金加持仓买一估值为分母，用基点比较。现金不足、价差或额度超限、亏损或回撤达阈值、频率已满都拒绝。禁止融资，非 USD、衍生品和指派敞口不能作为本组合输入。没有汇率折算、保证金融资、Greeks 或指派压力模型。

## Relay 与 Core 接入顺序

1. `gate.preview(raw, ctx)` 使用 RISK/PREVIEW，只返回 Verdict。首码取 primary，按序原因见 reasons，局部诊断见 detail。完整期权与畸形预览均走 OPT-01，禁止向股票事件拼接期权字段。
2. `gate.plan_t1(raw, ctx, intake, keys)` 使用 RISK/T1。先锁账户，按 K/I 分别读取原意图，确认无记录才传两个空元组。双键同一原单返回 REPLAY 和 replay_id，调用方仅返回原身份与现态。单键、异内容或多行冲突禁止重签。Keys 由可信调用方提供新 UUID，存储另行强制唯一。无合法意图或可信评估上下文时仅审计。可编码拒绝只保存拒绝决定、原意图和审计。
3. 放行提案的 decision 和 issuance 是 JSON 字节。解码后按 DATA-01 的 `outbox.record` 约定同事务提交。仅新建且放行时持久化原签发、独立 binding_hash、reservation 和唯一 READY。同步保存原输入快照、报价、主体与审计。示例预留 10000 美分对应 100.00 USD。冲突或异常整笔回滚，重取锁核实原记录。H2 后同锁同事务接收回执与待办，主动双向验证归属。
4. `dispatch.recheck(stage, raw, ctx, plan, fence, presented)` 每次从可信存储重读原提案、当前 Inputs 和 Fence，禁止复用旧复核结果。original_hash 是独立保存的 T1 摘要，work 依次为 I、R、授权 ID 和预留 ID。history_verified 需要真实核对原始签发、待办、回执、投递、账审、争议及释放证据。terminal_empty 要求终局、位置、订单和映射可读且为空。不能核实就阻断。摘要只能证明一致性。
5. EXECUTOR/T2 传当前持有的 Lease，须 READY 且证明从未尝试。由执行器在同一栅栏内唯一消费、条件更新及登记 Attempt，另存 `digest(asdict(attempt))`。EXECUTOR/CALL 临调用、LOCAL_SIM/H3 接受事务各传原 Attempt，核原尝试摘要、消费归属、当前租约和当前风险。复核通过只表明风险条件满足。调用一次性与 H3 终局互斥由执行器和网关保证。尝试后失效或不明即冻结、保留预留并对账，禁止重发。
6. `dispatch.existing_access(session, operation, scope)` 独立核 RECOVERY/CANCEL、RECOVERY/RECONCILE、LOCAL_SIM/REPORT 的操作权限。停机仍可鉴权，后续仍需独立核对原单、回报与来源证据。

## 验证与回退

在项目指定断网只读容器执行 `python -m pytest tests/risk -vv -rs -p no:cacheprovider`。并发例仅验证合成调用方持锁重读。未证明跨进程原子性、真实收件、派发、撤单、对账、到期释放、故障恢复或端到端交易。回退先停止新增风险，保留原事件、尝试、消费、预留和审计，冻结未决项，经独立评审另提回退 PR。
