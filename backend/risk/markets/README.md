# RISK-02 美港市场本地风控

仅用于 ADR 0003 固定合成日、SIMULATOR/A、live_enabled=false、allow_options=false。与 v1 共享不可变值类型，不改动旧事件或调用 v1 下单接口。股票只计算本地模拟决定和内存额度。没有授权签发、可领取任务、网关、成交或账本写入接口。

## 接入约定

一个模拟账户实验共用一个 `gate.MarketGate(read)`。由可信测试计划选择 route，调用 `preview`、`enter` 或 `before_call`。每次在同一实例锁内调用 `read(stage, route)`，一次性重读 `checks.Evidence`。读者不得回调本实例。上游负责一致性、完整性和鉴权。禁止用请求、旧决定或日志补齐证据。

- `Request.raw` 是带查询参数的 DATA-02 信封原字节。`quote_hash` 必须指向独立保存的原始报价字节 SHA-256。DATA-02 分别校验请求与可信 history 的唯一可见最新报价。仅 side、price_minor、qty、lots 可作为独立查询变化，原时点、静态绑定及信封必须一致。只读修订报价不可用于新增风险。
- `request_hash` 按顺序对 key、intent_id、strategy_run_id、strategy_version、expires_at、quote_hash、SHA-256(raw) 的紧凑 JSON 数组取 SHA-256。每次返回并追加 Audit，包含首码、请求摘要、已核实行情摘要、匹配的原请求摘要与本次预留分值。六处静态引用、摘要和 Audit 均不赋予交易权。
- PREVIEW 和 ENTRY 要求 RISK 会话，CALL 要求 EXECUTOR 会话。股票限 BUY LIMIT DAY、无费用、同币种全额现金。授权精确匹配策略运行、版本、市场、合约、币种、档位、策略开关、独立政策摘要与账户风险版本。行情与持仓年龄均须在 [0, 5000) 毫秒，时钟误差为零，到期等号拒绝。可信方须在撤权、断线、停机等失效后推进全账户风险版本。实例观察到这些状态时也会阻止旧版本恢复。
- 账户失效与请求首码分开处理。六条路由的三个入口都在同锁鉴权后记录风险版本。当前版本发生撤权、冻结、停机、健康异常、策略关闭或决策时刻缺失及格式损坏时，该版失效。时刻无法解析仍首报 CLOCK_UNTRUSTED，完整期权仍报 OPTIONS_DISABLED。缺版本的停机或撤权使最后已知版本失效，重复观察不累加。旧版本不能覆盖新版本。未鉴权、跨域会话不能推进版本。恢复后只有更高有效版本和新双键才可重新申请，原预留及审计保留。
- 组合是完整的单市场现金分区，USD 与 HKD 独立，不换汇。cash_cents 为预留前现金，recent_orders、outstanding 和 reserved_cents 只含本实例以外的同分区订单。按意图和预留双键核对未成交买单，完全相同的重复投影只计一次，冲突或 UNKNOWN 阻断。单笔按限价预留，持仓按卖一、未成交按限价与卖一较高者算敞口，集中度分母为现金加持仓买一估值。融资、跨币种敞口、衍生品和指派压力不在可表示范围，存在这些风险时必须标记组合不完整并阻断。
- 只有新股票 ENTRY 能产生 SIM_RESERVED。重投原键原意图重验后返回 REPLAY，同键异载荷或单键冲突报 INTENT_CONFLICT。CALL 要求原单、当前授权与原预留一致，替换本单重算额度。仅一次返回 SIM_RECHECKED，后续不重复。拒绝保留原预留。独立的 `checks.recovery_access` 只校验 RECOVERY 的 CANCEL 和 RECONCILE 权限，实际处理仍需核对原单。
- US-C、US-P、HK-C、HK-P 在任何入口均先核行情，完整输入经 OPT-02 仍为 OPTIONS_DISABLED。禁用预览不能成为股票授权。生命周期样本不属于查询格式。

## 复测与回退

在指定节点的断网只读容器内使用完整提交导出、DATA-01 与 Core 离线依赖。执行 `python -m pytest tests/risk_markets -vv -rs -p no:cacheprovider`，另用 `-q -s` 查看逐例输出，再执行 `python -m pytest -q -rs -p no:cacheprovider`。固定样本取自 `contracts/market-v2/{examples,vectors,rules}.json` 和 `tests/data/market_quotes.json`。可信合成输入见 `tests/risk_markets/conftest.py`。

只验证单进程、单实例。无持久化、跨进程原子性、重启恢复、预留释放或真实执行能力。不得用新建实例绕过未决记录。回退先停止新增风险，冻结未决，保留原始请求、行情、授权证据、预留和审计，另提独立复核的回退 PR。

## RISK-03 股票原单签发

独立证据版本 1.0.0，仅用于同一隔离实验。保留上文的 `MarketGate`。受信协调器另建一个账户级 `issuer.StockIssuer(read, read_locked)`，美港共用。它沿用 PREVIEW 和恢复权限校验，禁用旧股票 ENTRY 和 CALL 旁路。使用 `check(stage, route, issuance.Submission(risk, request, order), presented)`，检查 `Result.audit`，只有本阶段的新 `clearance` 可用于本阶段。

- 先取外层账户事务锁，再取模拟源锁，保持到该阶段提交或接受结束。所有写者、时钟和权限源须遵守同一边界。内部锁只串行化本实例。两个读者都由协调器安装，不得回调或从请求填充。各阶段 `read(stage, route)` 读取完整 Evidence，角色依次为 RISK、EXECUTOR、EXECUTOR、LOCAL_SIM。两地独立 UTC 时钟，共享账户风险版本。持仓、行情、授权和限额每次重算，外部挂单排除本实例已计入的占用。融资、换汇、Greeks 或指派敞口未覆盖时标记持仓不完整。
- `read_locked(stage, route, key, intent_id)` 返回 `issuance.Locked`。从受信同库取经审计核验的原签发，分别按双键读取摘要元组，空元组表示已证不存在。另读本实验全部原签发摘要与实际剩余预留分值对，每单一次。须与实例记录完全相符。缺项、回滚孤儿或读取不明冻结新增，禁止内存补签或换实例绕过。仅覆盖原单接受前的全额预留。后续成交、释放或重启由持久恢复流程处理。
- T1 的 `presented=None`。原行情 SHA-256、原风险请求指纹、`approval.intent_hash` 和 `order_hash` 分别核对四个原像。受信输入限定 run/v2，LOCAL_SIM 源实例与世代固定。首次 SIM_ISSUED 生成独立决定、授权和预留 ID。窗口起点取签发时刻，终点取请求与授权到期较早者。Relay 将原件、完整 Issuance、`oms.market.validate(request, clearance.observation)` 的结果、预留、outbox 和审计同事务固化。`Issuance.digest()` 使用规范 JSON，`original_hash` 专指 OMS 原件摘要。摘要用于对照，不能充当授权。相同双键重投返回 REPLAY 和原记录，无 clearance。存量只投影一次。
- READY 换租后，只有证实锁内原件、额度、终局空证据、当前租约均有效，且未领取、无消费、尝试、票据和 Grant 时，才将已核身份且世代严格更早的请求单独记为 LEASE_INVALID。旧租约本身可以已过期，格式必须有效。该请求无许可，当前持有者仍须从头复核。其他租约异常沿用原阻断，已有冻结不会解除。
- T2 出示 Lease，读已提交原单、READY Fence 和原源 Terminal。仅一次通过。Relay 同事务唯一消费、写尝试，claimed_at 取本次 Observation.now。CALL 与 H3 均出示已提交 Attempt，独立读 ATTEMPTED Fence、Terminal 和实际 ticket 规范摘要，核消费归属和租约。CALL 返回 Grant 与 Review。Bridge 在接受锁内执行一次 H3，读取实际 Grant 与 ticket，重新生成 Review 并比对 CALL，禁止重复消费。任何失败均不得以原许可重发或释放。接受日志、消费事务、H7 与记账在其他模块。
- `counts` 为本实例累计签发、预留、CALL 和 H3 通过数。`issuances`、`reservations`、`audit` 提供只读快照。四份完整期权请求仅拒绝并审计。跨进程、事务回滚和全链路的调用与持久写入仍须独立观测。

合成样例与故障矩阵见 `tests/risk_markets/test_stock_issuance.py`。使用上文两条 pytest 命令分别在独立空库运行。异常先停新增写入和消费，冻结未决，保全原件、签发、预留、消费、尝试、游标及审计，另提非作者复核的回退 PR。
