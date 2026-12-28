# SIM-01 本地模拟网关

每个实验只有一个 `Gateway`、一个已消费的 T2 尝试和一个独立的合成账户。固定为 SIMULATOR/A、LOCAL_SIM/sim1、journal-1、SYNTH 股票、BUY LIMIT DAY、整股、USD 和零费用。开关必须显式为 false。测试独立传入本地合约目录，合约 ID 为 SYNTH，合成场所为 LOCAL_SIM，最小价位为 1 美分。初始 1000.00 USD、零股，无其他订单或未结。不得将本例的目录、标识或权限用于其他市场。

## S21 空载启动

每个新进程只调用一次 `backend.simulator.startup.start(envelope) -> str`。由受信调用方传入已解码的原输入对象。配置缺失传 `{}`，其余为 `{"configuration": {...}}`。按 v2 原样展开变体，保留外部适配器标签和虚构存在标记。危险开关只出现在待拒输入中。禁止传入真实凭据或把输入写入环境。

只接受 SIMULATOR、A、synthetic、in_process 和原生布尔双关六项。多键、缺键、非原生类型及配置不符均返回 `CONFIG_UNSAFE`，不初始化。通过 `_validate` 和原 `Config.check` 后，才构造一次 `gateway._LocalSimulator`，完成空日志和初始指纹后返回 `READY_OFFLINE`。订单网关也使用该记录器，空载启动不建 Gateway、不接订单与源库。同进程重复调用报 `START_ALREADY_ATTEMPTED`。重启须等首代排空后由全新进程重新取输入并校验。

专项 `tests/simulator/qa03_startup.py::test_s21_config_restart[名称]` 沿用原九个名称。仅在监护、隔离与断言前置齐备后单选。每例在两个顺序启动的独立解释器中检查实参、校验返回、记录器构造和入口实返。这里的 ALLOW_OFFLINE 表示校验成功返回配置，LOCAL_SIM/in_process 取自实际构造入参。只记录当前线程的局部事实。调用方须独立保留两代原件、账态和从导入前到后代排空的监护记录。局部轨迹不能代证 O1、O5、O6 或全域零变更。

## Relay 接入

可执行样例在 `tests/simulator/conftest.py` 和 `test_gateway.py`。外部事件采用 `contracts/v1/events.schema.json`，以 Core 的 `decode` 校验。业务代码不导入测试模型。所有时间输入用相对 2026-01-05T14:30:00.000Z 的整数毫秒，实验时长小于 24 小时。价格为两位小数字符串，内部以整数美分计算。

1. 受信本地适配器构造 `Gateway(config, origin, local, review, resolve, fault=None)`。独立读取 T1 原始三份事件、签发摘要和 T2 的 Attempt、摘要、日志世代作为 Origin。Local 包含当前读取的签发、消费归属、尝试、原预留、待办、outbox、订单和映射。元组为空表示确认已读且为空。缺证用 None。history_verified 必须由 OMS 核实收件、回执、别名、争议、确认、原账和释放历史后提供。Review 由受信风控提供，包含对原尝试摘要的当前复核、限额结论、时效、行情授权、健康、停机、撤权、冻结和租约。摘要只用于比对。网关不签发授权，不读取或修改账本、预留或 Outbox。
2. `resolve(session)` 在锁内返回 `(DOMAIN, frozenset(actions), principal)` 或 None，须是只读、无重入的可信解析器。submit 要求主体与原持有者相符。read、cancel、seal 分别授权。control 仅供本地实验驱动器发布已验证的变化和模拟撮合，不向客户端提供。调用者通过 `refresh(session, local, review)` 在同一把锁更新输入。时钟、epoch 和风险版本不能倒退。风险失效后原尝试禁止再次产生新提交。换租后仍可独立封存未决尝试。
3. OMS 在临调用先 `preflight(session, ticket)`，成功者只调用一次 `submit(session, ticket)`。禁止用 submit 恢复未知结果。网关在 H3 重验原尝试和当前输入，与 `seal(session, ticket)` 互斥。返回不可变 Outcome 和原响应。显式重复调用返回原结果并计 C。异绑定拒绝。业务拒绝也计 S。用 `counters(session)` 查看 C、S 及逐次结果码。
4. `lookup(session, ref)` 按原 R 返回 Outcome 或 None。None 只表示无可返回的终局。`match(control, ref, execution_id, qty, price)` 用正整数股数模拟单笔成交。可在客户端断线期间调用。重复 X 同内容返回原回报。`cancel(session, ref)` 只产生 CANCEL_PENDING，`finish(control, ref, "CANCELLED")` 确认前仍可成交。EXPIRED 须单独注入。已完成订单不会被迟到撤单覆盖。
5. `replay(session, ref, sequences=None)` 返回按源序或指定序号元组排列的 Callback。回调 ID、提交位置和原始 JSON 字节固定。用 `verify_callback(session, ref, callback)` 核对原件。原始 ID 与 v1 的 E、M、X 分开保存，STATUS 不产生经济增量。FILL 的 qty_delta 为单笔股数。回报引用放行决定事件、原 correlation_id、intent_id 和 client_order_ref。向 OMS 传原件，收件时另记当时的接受及映射事实。H4–H6 的写入和裁定由下游负责。
6. `query(session, ref, revision)` 以当前争议版本追加屏障，返回 v2 的七流清单、页及完整提交前缀。每页一行，空流有终页。终局使用已审向量的位置 7 或 2，之前的 MARKER 无经济效果。撮合与终态分别占独立位置。ACK、PARTIAL 和 CANCEL_PENDING 是通知，H7 非终态订单为 OPEN。`snapshot.watermark` 计算收到的连续前缀。核对时必须以 `complete(session, ref, snapshot, revision)` 与源内当前日志重新投影比对，不能单看包内数字或摘要。`reread(session, ref, watermark)` 重取既往屏障的原截面，不推进水位。旧截面可比对历史，不能当作当前证明。

## 源端提交和退出后只读

原表 S01/S02 接线时给原 `Gateway(..., source_dir=root)` 传入本次实验专属的**尚不存在**的子目录。父目录须为受信的本地可写存储，并跨读写进程保留。省略参数仍为内存模式。目录已存在时拒绝第二个写者，退出后也只读，禁止清目录、换目录重试或降级到内存续派。

原 H3 锁内先复比旧前缀，再将每次增量和水位提交到同一 SQLite 事务。源记录及原回调字节在 `source.db`，水位在同文件系统的 `checkpoint.db`，两库使用回滚日志和 FULL 同步。新只读连接复核后才更新实例并返回。持久化或复核失败后该写者停写。提交结果不明时保留预留，禁止调用 submit 或 match 补证。

```python
from backend.simulator.source import read_committed

cut = read_committed(root, config, origin, resolve, "oms", ticket.ref, retained=prior)
```

独立保留本次目录、T2 的原 `Origin` 和最新已见水位。首次确认从未观察过时传 `prior=()`，之后传 `prior=(previous.checkpoint,)`。已观察但缺水位时须停，传 `(None,)` 会拒绝。新进程按原域、世代、R 和原绑定独读，无需原实例、OMS 映射或 ACK。核 `cut.outcome` 与首回调后才可交映射，用 `cut.callbacks` 逐字核原回报，用 `project(cut.records, 10)` 核源端成交。重放 I 查原单，E1 只撮合一次，再按源序重取原回调。

两文件同退只能借助独立保留的较新水位识别。没有可信外部上界时，读到的前缀不能证明其后无提交。该入口不提供跨进程写者恢复、独立监护、持久调用计数或账本证明。专项见 `tests/simulator/test_source.py`。

## S01/S02 消费 ACK 接收

限 #50、#53（含 #51）和 #54（含 #52）的联合版本，独占本地合成库，双开关关闭。入口在 `backend.simulator.consumption`。沿用 #54 的 `connect`，每次给同一实验提供全新、限时、空闲的自动提交连接。

1. `view = t4.initialize(db)` 后、首次收件前仅一次调用 `enroll(connect, t4, view.cursor)`。确认空裁定和空资格后独占创建 `t4.root / "consumption"`。源端目录与该子目录分开保留。原网关退出后禁止重建任一写者来补记录。
2. 父进程独留每投结算前的原 `pending`（含完整收件 xid 序列、操作号）及上投独读的整段 `kept`，首投用 `()`。联合裁定确交后，按下例仅一次交本投。未作末屏障时 `tip=None`，否则传独立保留的末水位。

```python
inbox = Receiver(connect, t4, pending, kept, final_checkpoint=tip)
sender = AckSender(connect, inbox.deliver)
attempt = sender.send(t4, pending, final_checkpoint=tip)
```

3. 保留发送首错和 `sender.attempt`，无论是否收到返回，都可另进程用原件新建只读调用。读口不接收发送结果，不依赖活网关、原接收对象或 ACK 消息。

```python
checked = Receiver(connect, t4, pending, kept, final_checkpoint=tip).read()
```

独读返回按投次排列的 `tuple[Receipt, ...]`，末项含接收方原号、资格原 xid 和持久消息。发送成功本身仍为 UNKNOWN。复比本投原件和已有返回，全部相符才保留 `kept = checked`。异常时只读查证，缺证、冲突或结果不明即停，不续投、不重发、不重结、不另释。复读须使用当前已裁队尾的原 pending。后续投已裁时，连同当前投核整段历史。

接收端在发送者持锁期间仅以普通只读查询核联合裁定、资格与 E1，另在接收方 SQLite 事务内核前缀及双唯一键，提交回执和水位。同投同件返回原回执，操作号冲突或缺件拒绝。接收方无权更新源、账或 OMS。无跨库原子性或共同回退保证，依赖独立保留的游标、水位及前驱回执。

专项仅在原监护和隔离前置齐备后逐节点运行，每节点独立新库与目录。例如 `python -m pytest 'tests/simulator/qa03_consumption.py::test_read_after_writers_exit' -vv -s -rs -p no:cacheprovider`。

| 同文件节点 | 各参数 ID 独立选择 |
|---|---|
| `test_distinct_deliveries_and_same_delivery_duplicate` | 无 |
| `test_conflict_keeps_original_receipt` | 无 |
| `test_wrong_binding` | `scope`、`generation`、`binding`、`ref`、`attempt_id`、`reservation_id`、`execution_id`、`callback_id`、`position`、`raw_sha256`、`n`、`intake_xid`、`operation_id`、`verdict` |
| `test_return_is_not_confirmation` | `lost`、`return-only` |
| `test_second_stops_without_proof` | `prior`、`head`、`row`、`slot`、`swapped-op` |

## S11/S12 同单五投的消费 ACK

联接 #67 的输入、#68 的分笔 T4 和 OMS 联合结算。入口沿用上节 `enroll`、`Receiver.deliver` 与 `Receiver.read`。只接受显式 `parts="S11"` 或 `parts="S12"` 且 `ledger_only=False`，不得带 recovery。接收端用 `t4.observe` 核分次耗用和完整账审。保留无 parts 时的单成交限制及原读口。必须使用同一实验的原输入、完整撮合检查点、首次投递前的空游标和逐投原 pending。

| 案例 | 到达投次 D1–D5 对应源序 | 消息 execution_id | 裁定 |
|---|---|---|---|
| S11 | 2、2、4、4、2 | qa-p1、qa-p1、qa-p2、qa-p2、qa-p1 | BOOKED、DUPLICATE、BOOKED、DUPLICATE、DUPLICATE |
| S12 | 4、1、2、5、3 | qa-p2、None、qa-p1、None、None | BOOKED、STATUS、BOOKED、STATUS、STATUS |

接收端从原源库按 R 和撮合检查点独读，逐件核 `t4.part_callbacks(final_checkpoint=tip)`。位置 8 同时对应 P1 和 PARTIAL，须比回调 ID、位置和原字节。逐投以实际到达号、账本绑定、原回调号和字节摘要重算操作号，核原收件 xid、审计、累计账批、资格和前驱回执。D1、D3 分别有新批，其余投仍各有独立回执。状态消息的成交键严格为 None。

每投联合提交后仅发送一次，发送实返和新连独读整段回执均匹配才留存。续投前以原 pending 重读前缀。末屏障后带独留的 `final_checkpoint` 重读。丢返回时可读回已提交回执，保留首错并停止续投。缺证不重发、不重结、不另释。

仅在指定隔离监护齐备后逐节点独占新库。前缀为 `tests/simulator/qa03_parts_receipts.py::`，每个参数单独选择。

| 节点 | 参数 ID |
|---|---|
| `test_original_plan_before_intake` | `[S11]`、`[S12]`，仅核原件与实例账，不建收件库 |
| `test_enrollment_before_delivery` | `[joint]`、`[ledger-only]`，核初始准入和独立账务模式建目录前拒绝，依赖 #68 |
| `test_five_confirmations_after_exit` | `[S11]`、`[S12]`，依赖联合路径 |
| `test_stop_before_next` | `[same-fill-old-op]`、`[ack-with-fill-key]`、`[ack-return-lost]`、`[partial-for-p1]`、`[filled-with-fill-key]`、`[p1-for-partial]`、`[partial-return-lost]`，依赖联合路径 |

## S14 先封存、后提交位置 1

仅在封存正例使用 `backend.simulator.gap.GapGateway`。保持双关、独占新目录和原 T2。普通 `Gateway` 的 BEFORE_ACCEPT 仍无持久 PENDING，普通封存仍同交 1、2。传输省去 1 不能通过迟交检查。

1. 构造 `gw = GapGateway(config, origin, local, review, resolve, source_dir=root)`。沿原 CALL、preflight 和 H3 复核，仅调用一次 `gw.submit(ticket.owner, ticket)`。锁内先永久拦截接受，提交 PENDING 后才抛 UNKNOWN。OMS 另行冻结、保留原预留。提交或回读异常只读查证，不续写。
2. 首次独读 `p = read_gap(root, config, origin, resolve, "oms", ticket.ref, retained=())`。保存检查点和整件。此时无终局，禁止把空日志当成零接受证明。后续每次用 `retained=(最新已见检查点,)`，已丢失时停步。持有入口、封存、控制和查询分别要求原 owner 的 submit、seal、control 和 read 权限。
3. `gw.seal("recover", ticket, revision=tx.revision, pending=p.checkpoint)` 同交位置 2 终局和位置 3 屏障。独读得 `old`，须与首件同前缀，并与 `gw.query("oms", ticket.ref, tx.revision)` 核同一缺序截面。W0 无完整页，保持 HOLD。由 OMS 核原 I 重放及新 J 阻断。
4. `gw.commit_marker("venue", ticket, sealed=old.checkpoint)` 单独提交位置 1。先以 `as_of=old.checkpoint` 新连重读旧件，再省略 as_of 读最新件 `new`。旧件仍为 [2,3]。新件保存三个独立提交及其原行序，逻辑序为 [1,2,3]。已见新头后再查任何旧件都传 `retained=(new.checkpoint,)`。退出后只准原引用独读，不重建网关。
5. 复比 `new.commits[:2] == old.commits`、原票与 PENDING 号。另核 `old.acceptances == new.acceptances == 0`、无订单号、回调或成交。锁内独读原前缀和新头，取 `proof = new.snapshot()`，交 #72 的 `require_sealed_history(tx, origin, gw, proof, old, new)`。仅新 W3 可核齐七流。网关不代证本地 orders、mapped、授权归属、账实或释放。

每次写入在单独的 SQLite 顶层事务内产生本地提交标识、写整帧并推进检查点。物理序取帧序，帧内行序取原数组顺序。两个文件共同回退依赖外部保留的最新检查点检出。本地标识仅在该实验中使用，不能代替 PostgreSQL xid 或独立监护。专项见 `tests/simulator/qa03_gap.py`。

## 可注入故障及限制

- 通过鉴权的 `refresh` 若抛错，在释放 H3 锁前永久阻止本次 T2 新增接受，并向调用方原样抛出异常。`fence_reason(session)` 需 read 权限，返回首次持续拒因或 None。时钟缺失记为 CLOCK_UNTRUSTED。即使恢复同版输入，原尝试仍报 FENCED。时钟、租约世代与风险版本各自保留已读整数高水位，任一回退报 FENCE_REGRESSED。上游仍须在失效时推进版本。此标记不代表封存，不能用于释放预留。先接受则原终局和回报保持不变。

- 构造时选 BEFORE_ACCEPT 模拟已进入接口但未接受，LOSE_ACK 模拟已接受后丢失回执并断线，REJECT 模拟已收单后 SIM_REJECT。重连须显式 refresh。H7 可指定 timeout=True、omit_page（从 0 计）或 omit_position（从 1 计）。每个实验仅用原实例恢复。
- 实验假定本地受信输入与源日志可靠。单进程锁只对经过该实例的变化排序。内存模式进程退出会丢失记录。禁止重建实例续派或用恢复后的映射补造旧证据。历史重投与校验成本随日志增长，仅适合小型样本。
- 完整仅指网关当前截面。查询为空、超时、缺页或标识冲突均保留未决状态。调用方仍需独立核对连续前缀、历史确认、争议时序、原授权、成交明细及全账。未接 OMS 与账本共享事务，不能据此释放资金、补账或解除冻结。30 秒升级、阻断新键、普通意图重放次数和唯一记账批次须由 OMS 与账本联测。
- 在项目规定的断网只读容器内执行 `python -m pytest tests/simulator -vv -rs -p no:cacheprovider`。回退先停新增风险，导出原始事件、尝试、预留和审计，冻结未决项，另提独立复核的回退 PR。
