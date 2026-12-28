# CORE-01 模拟账本

每个实例仅用于独立的 SIMULATOR/A、LOCAL_SIM 实验。正常记账要求一笔已接受且已映射的订单，空账实例分别用于隔离回报或验证读权限。使用仓库根目录的 `contracts/v1/events.schema.json` 和 ADR 0001。入口见 `tests/core/conftest.py` 和 `tests/core/test_api.py`。只有进程内构造函数，无默认账户、授权、网络服务或发单入口。

## 接入

1. 可信本地适配器分别提供原始 OrderIntent、RiskDecision 的 UTF-8 JSON 字节、已核验的 Acceptance 和分币种期初现金。Acceptance 代表上游已确认的签发、消费、接受和映射事实。测试显式构造合成凭据，产品接入须从受信记录读取，禁止从回调或请求生成。两个开关都须显式为 false。
2. 用 `Ledger.consume(raw, source=..., callback_id=...)` 传入完整 ExecutionReport。来源与原始回调 ID 由适配器提供。未绑定输入只在独立隔离日志保留摘要和原因，不向账户暴露原文。不支持的消息需由上游隔离保留脱敏原件。
3. `create_app(ledger, resolve=..., record_access=...)` 注入可信会话解析器和独立访问审计。解析器对未知或失效的合成 Bearer 返回 None。禁止将请求头中的角色或账户映射为授予的权限。两个只读路由均要求同域，拒绝查询参数和重复身份，越权统一 403，历史不一致返回 503。

|GET 路径|角色与权限|结果|
|---|---|---|
|`/v1/SIMULATOR/accounts/A`|VIEWER 或 AUDITOR 且有 account:read|分币现金、USD 可用和预留、SYNTH 持仓、批数及冻结原因|
|`/v1/SIMULATOR/accounts/A/audit`|AUDITOR 且有 audit:read|投递裁定、成交分录和首个对账差异，按提交顺序|

## 空账鉴权（S19）

仅限进程内。调用方先从本次独立读回核实 T1 拒绝、无签发、无预留及 A 初态。使用原库、模式、锁内保留的 T1 事务号和原组合域，不能从 URL、待拒意图或授权变体取域。示例沿用 S19 的 `database`、`units` 和 `ctx`。

```python
((writer, xid),) = units
binding = EmptyRead(database[0], database[3], xid, ctx.portfolio.scope)
book = Ledger(intent=None, decision=None, accepted=None, empty=binding,
              cash={"USD": amount(ctx.portfolio.cash_cents)},
              live_enabled=False, allow_options=False)
app = api.create_app(book, resolve=resolve, record_access=access.append)
```

同一 A 查看者访问 B，沿用原鉴权依赖，预期 403、FORBIDDEN、no-store、单条脱敏访问记录。请求前后用同一实例和原绑定核 `book.empty_read_attempts(binding) == 0`。独立 A 对照授权后进入一次，空账无已核订单历史，返回 503 HOLD。两案均不提供余额，无回调登记、收件、核销或恢复。计数只覆盖该实例的 `account()` 入口，不能证明事务来源、独立全程监护或其他实例。见 `tests/core/test_s19_empty_read.py`。

## 空账拒收（S20.4）

本地适配器在投递前固定 `EmptyIntake(pin, ref, caller_id, receiver_id, call_id, callback_id, raw_sha256)`。pin 依次包含库、模式、运行号、SIMULATOR、A、LOCAL_SIM、实例及代次。ref 来自原意图，摘要取待投原始字节。不要从回报选择账户或伪造接受、预留。合成输入与用法见 `tests/core/test_empty_ledger.py`。

```python
ledger = Ledger(intent=None, decision=None, accepted=None, empty=binding,
                cash={"USD": "1000.00"}, live_enabled=False, allow_options=False)
result = ledger.consume(raw, source="LOCAL_SIM", callback_id=binding.callback_id)
entry = ledger.quarantine_audit(pin=binding.pin, call_id=binding.call_id)
```

同一实例只接一次。原件或回调号不符会耗尽本次机会。匹配时，错传输来源先记 `SOURCE_UNTRUSTED`，E1 仅改环境为 LIVE 记 `ENVIRONMENT_MISMATCH`，同域合法回报无原单记 `NO_BOUND_ORDER`。三者均在收件前记隔离原因并返回 `QUARANTINE`，不占事件、消息或成交键，不产生交易分录。空账不提供账户视图或交易恢复。

隔离记录仅在本进程内，按原 pin 和调用号读取副本。返回中断时保留原实例和审计，不据此推断调用方已收到结果，不重投。停用时先停止投递并保全记录，再撤回空账调用及代码，无数据库迁移。

## 记账和恢复

- 仅 SYNTH、BUY、整股 SHARE、USD。输入为两位小数字符串，内部为整数分。每笔借记证券成本、贷记现金各为增量股数乘实际价，预留按余量乘限价重算。其他三字母币种只保留原币两位小数余额。无可信汇率时点和估值，`fx_as_of`、`total_value` 均为空。
- 同域依次核 event_id、来源与 report_id、来源与 execution_id。回报序号只用于状态排序。重复成交保留新别名和审计，异价、别名冲突、超量或超价阻断新成交。只允许零费用。更正按域、来源和 correction_id 去重并关联原成交，进入待核，禁止自动冲正。状态回报不扣款，终态通知不能释放剩余预留。
- 同一把锁内先固定收件，再提交包含审计和借贷分录的回执。每次重读按原序验证回执并重建持仓。断线后同一实例调用 `recover()` 处理队首未提交项。保留已提交回执后原键重投可去重。内存和单次重读开销随投递数线性增长，适用于小型合成样例。
- `reconcile` 比对同源同域完整现金字典、股数及 USD 预留。差异保留原账并停写。只比较本地快照，无权补账、解除争议或释放预留。禁止用新实例绕过冻结。跨进程恢复、持久化事务、Outbox、H7 来源证明和多订单接入待上游契约。

## 隔离验证

在批准的断网容器内，从仓库根目录使用 Python 3.12 和预先准备的 wheel 目录执行。应用和测试不需要外部连接。

```sh
python -m pip install --no-index --find-links=/wheels -r tests/core/requirements.txt
python -m pytest tests/core -q
python -m pytest -q
```

QA-01 样例仅比较账本投递、批次和金额。没有模拟提交计数、真实进程重启或全生命周期网络观测。回退时停止写入并保留收件和审计证据，经独立 PR 回退代码，禁止用缺失历史的实例继续写账。

## QA-03 单笔 E1 持久账本专项

`t4.py` 是独立的合成实验适配器。仅支持一库一域一单、S01/S02 的 SYNTH 全成、零费用、两个开关关闭。依赖 #50 的持久源及 #51 的原始接线，未接 HTTP。订单、成交、水位、权限或历史无法核实即停，保留原件和预留，禁止重发、另释或按空账恢复。

1. 由可信调用方保留原 Origin、T1 绑定、REPORT 会话、源目录、配置与解析器、撮合水位、期初 USD、原 E1 成交键和撮合前核实的 OMS 版本及指纹。仅新实验在撮合后调用一次 `T4.initialize(db)`，返回初态 View。每次提交的 Cursor 须另行保管，禁止从待核表倒推。外部独立保全、共同回退检测及跨库原子性仍未证。
2. 每投用空闲连接调用 `pending = t4.receive(db, view.cursor, callback)`，原回调号、位置及字节逐一核齐后单独提交收件。队首未裁时禁止重收。每次写前先锁 OMS 账户行，再保护原事实、审计和 DATA 交接表以及 Core 四表，复核历史至现锚、原签发、唯一尝试、预留、映射和源端 ACK、MATCH、FILLED。该表锁粒度仅适用于独占实验。
3. Relay 在同一库同一连接的最外层 `store.locked(db, "T4")` 内、改动 OMS 前调用 `view = t4.settle(tx.db, pending)`。若 tx 为 None，保留损坏标记并停步。正常时每次新裁定仅调用一次 `Ledger.consume`，回执、审计、首批借贷和游标同事务。全部异常穿出最外层，锁到事务结束，返回值须待提交确认。H5 回滚保留队首。H6 丢确认只能新连核原序、原批和耗用，未证保持 UNKNOWN，不重结。
4. 本专项只写 Core。Relay 接入时仅首个 `view.receipts[-1]["result"] == "BOOKED"` 可在同事务核原号与全额、登记 `tx.add("qa03_spend", asdict(view.posting), view.posting.execution_id)`，将原预留 10000 分转耗用并记 FILLED 及审计。重复裁定的 batch 为空，view.posting 指回首批，须已见同事务原耗用，禁止后补。当前独立节点断言 OMS 仍 OPEN、预留 10000 分，账本预留归零不证明 OMS 核销。短期实验用 xmin 交叉核插入事务，不作长期凭据。
5. 进程退出后用新连接 `t4.observe(db, expected_cursor)` 在只读一致快照中重建原账。若已追加最后一次七流查询，另传 `final_checkpoint=tip`，同时保留撮合水位。只读不产生消费 ACK。撤回时停写、保全源目录、水位、数据库与未决项，另提反向 PR。

### 事务归属与重启

收件、结算在锁齐后复核前四次提交，独读在一致快照中复核同一条件。T1 的 DATA 收单、原件、绑定、预留与审计必须同笔，T2 的尝试、摘要、授权消费与审计必须同笔。另核 RECEIVE 与 CALL 的对应关系。四个事务号必须互异，一并绑定初始游标。仅原样重写预留或尝试分别拒于 `T4_RESERVATION_TRANSACTION` 或 `T4_ATTEMPT_TRANSACTION`，收件前保留 0/0，结算前保留 1/0。

每投插入前从当前顶层事务取得完整 xid8，提交后由调用方在库外保留 `Cursor.intake_xids` 原序元组。结算与重启传完整游标，只推进已证的计数。历史及待结行的 `intake_xid` 必须等于原号，`xmin` 等于其低 32 位。缺号、同值换笔或两列同换均拒于 `T4_INTAKE_TRANSACTION`。只增加收到数无法恢复丢失的原号。收件提交不明且缺独立原号时保留 UNKNOWN，禁止从表中补号、重收或重结。仅适用于本次短期空库实验，未覆盖外部游标与数据库共同回退、事务号回绕或原件长期保管。

显式选择 `tests/core/qa03_t4.py` 的单个节点。须先满足 QA-03 原隔离、离线 data 依赖、独立全程监护、临时盘和 WAL 余量要求。每节点使用全新一次性空库与独占临时目录，禁止整文件共库运行。以下为就绪后的示例。

```sh
python -m pytest 'tests/core/qa03_t4.py::test_s02_three_deliveries_after_exit' -vv -s -rs -p no:cacheprovider
```

### QA-03 消费 ACK 发送端

仅限上述短期独占空库。依赖 #50 的源端和 #53（含 #51）的联合裁定与独读。双开关关闭。新建实验时一并创建 `t4_ack_slot`，旧库缺表或缺行即停，禁止补建历史资格。

1. Relay 每投单独留存 `pending = t4.receive(db, view.cursor, callback)`。其中 `received` 是投次，`operation_id` 是结算前由原账本按绑定、投次、回调号和原字节摘要计算的指纹，须等于本投回执的 `transaction_id`。三投同 E1、三个操作号，不能以成交键或收件事务号代替。H6 即使结算进程未返回也只用原 pending 独读，禁止倒填或重结。
2. 在联合结算事务退出后调用 `sender = AckSender(connect, deliver)` 和 `result = sender.send(t4, pending)`。如源端已作最终查询，另传原 `final_checkpoint=tip`。connect 每次提供同一实验库和 schema 的全新空闲自动提交连接。发送端持有账户与历史锁，新连执行 `backend.oms.qa03.observe`，核当前投次、操作号、原批、唯一耗用和裁定审计后关闭独读连接。仅允许刚裁定的队尾。只入 Core 未核销的节点不具备发送条件。
3. 每投资格随 T4 裁定插入。发送前另连仅一次性占用与原裁定同事务的资格，独立提交，锁内再核资格、原源端水位、读权和账本后调用 Bridge 的本地 `deliver(message)`。回调须有界，不能重入同账户或发单。占用后中断可能未调用，资格不能证明发送。丢确认、权限失效、回调异常均停步，不回收资格、不自动重试、不重结或另释。
4. Bridge 按 `ConsumptionAck` 的 scope、generation、binding、ref、n 和 operation_id 对原件，另核 attempt_id、reservation_id、execution_id、callback_id、position、raw_sha256、intake_xid 和 verdict。进程内 `sender.attempt` 在调用前登记，抛错原样传出，`returned=False`。正常返回保留 `response` 原值，包括 None 和 False。即使返回成功，本端 `receiver_status` 仍为 UNKNOWN。须由接收方另行持久去重并独立读回同投原回执后，Relay 才能确认并推进。源端订单 ACK、发送资格、进程内尝试和本地管道收包均不能代证。跨库原子性、共同回退和父进程失证恢复均未证。

就绪后每个节点单独用全新空库和目录，命令示例为

```sh
python -m pytest 'tests/core/qa03_ack.py::test_h6_send_after_writer_exit' -vv -s -rs -p no:cacheprovider
```

其余节点同文件，方括号内每个取值独立选择。D2、D3 用原 S02 已投前缀分别核当投，不据发送结果发起下一投。

|函数|参数 ID|
|---|---|
|`test_duplicate_operation`|`[D2]`、`[D3]`、`[stale]`、`[wrong-op]`|
|`test_no_retry`|`[negative]`、`[lost]`|
|`test_missing_evidence`|`[pending]`、`[core]`、`[op]`、`[history]`、`[rewrite]`、`[slot]`|
|`test_access_lost_after_claim`|无|

### QA-03 S07/S08 冻结期间的原单回报

范围限定为[恢复协议](../../docs/architecture/simulator-recovery.md)的 H3、H4、H7 和已映射原单的完整迟到成交。仅处理原 E1 的真实模拟回调。冻结仍阻止新增风险，不补造回调、解冻、重发、冲正或另释。无恢复交接时仍要求第 4 笔为 CALL 且映射同笔、未冻结。#61 两个旧 boundary 对照不传新参数，仍应拒于 `T4_ORIGINAL_TRANSACTION`。

Relay 在原 `T4(..., oms_anchor, recovery=proof)` 传 `backend.core.recovery.Recovery`。父进程须在相应时点保留以下输入，不能在结算时从待核行反推。示例见 `tests/core/qa03_recovery.py` 的 `Capture` 与 `original`。

|时点|交接与校验|
|---|---|
|CALL 前及接受后|原案号、同库身份（#61 的 database 前七列）、call.owners、CALL xid8 和首次接受检查点。核 CALL 已回滚、T2 原尝试与消费未换笔。|
|RECOVER 后、T3 前|独立连接在两次 H7 交件前分别留版本 4 控制行 xmin、指纹，要求相同。留两次实际传输件各自的 `digest(asdict(snapshot))` 和源提交检查点。首件 S07 缺 fills 页或 S08 摘要错误均不能恢复映射。|
|T3 后|原提交返回的 xid8、独读版本 5 与指纹。核 T3 已提交、映射与审计同笔、原 ACK 同字节，逐笔重建状态、事实和增量。S07 成交/终态在 8/9，屏障在 10/11。S08 屏障在 8/9，OPEN 后才有成交/终态 10/11。两道屏障必须为同单、同代、争议版本 4 的全账户查询。第二件须与源端连续原档重新投影的全部七流一致。|
|T4 每投|原 checkpoint 参数为原成交及两屏障均已提交的版本 4，末位置 11。初始化、收件、结算及重读共用校验。只在 Relay 的 `backend.oms.qa03.settle` 最外层事务中联合记账和耗用。仅 Core 返回不能证明 OMS 已交。新连 `observe` 核实后才进入消费 ACK。|

专项复用 #61 组合中的原 OMS 工作者、#53 联合核销及 #54/#56/#57 确收。S07 取得 D1 严格实返和独立持久回执后才重取 D2。同 X 仅一批，零费，借证券、贷现金各 100.00 USD，耗用原预留 10000 分，另释零。缺证即停，保全未决与既有账批，不重结。保留双关、独占临时空库、同一源实例和受信父进程限制。RECOVER 的 xmin 仅为本轮短期行版本。未证回绕、共同回退、跨库原子性和外部独立保全。

就绪后每个节点仅选一次，各用新库和目录。例如

```sh
python -m pytest 'tests/core/qa03_recovery.py::test_frozen_original[S07]' -vv -s -rs -p no:cacheprovider
```

|函数|单选 ID|
|---|---|
|`test_frozen_original`|`[S07]`、`[S08]`|
|`test_stop_before_write`|`[recover-S07]`、`[mapping-S07]`、`[t3-S07]`、`[missing-S07]`、`[wrong-S07]`、`[bad-S07]`，另六个把 S07 换为 S08|
|`test_s07_both_barriers`|无。只改已读副本，分别移去或换掉一处屏障，未改源库。|
|`test_s08_unbound_callback`、`test_direct_frozen_still_held`|无。分别拒绝错回调和直通后冻结。|

### QA-03 S11 / S12 同一订单分次耗用

仅与 #67 组合使用。保留原 T4 构造位置参数，首投 execution_id 分别为 qa-p1、qa-p2，另传关键字 `parts="S11"` 或 `parts="S12"`，不得和 recovery 混用。仍由可信父进程在 #67 的 READ_MAPPING 后留存 OMS 锚、两次撮合后的完整源检查点、每投原 Cursor 和回执。省略 parts 时原单成交限制不变，#67 原边界仍应建表前拒绝五件。

|用例|到达对应源序|逐投裁定|各投新增耗用（美分）|
|---|---|---|---|
|S11|2、2、4、4、2|BOOKED、DUPLICATE、BOOKED、DUPLICATE、DUPLICATE|4000、0、6000、0、0|
|S12|4、1、2、5、3|BOOKED、STATUS、BOOKED、STATUS、STATUS|6000、0、4000、0、0|

- Relay 仍按 initialize、逐投 receive、原账户最外层事务内 settle、提交后新连 observe 的顺序。五投分支的 `view.postings` 按首次入账投次列全部批次。仅 BOOKED 的 `view.posting` 为本次新批，n 分别为 1 和 3。Relay 须同事务用 execution_id 作键追加 `qa03_spend`，值为 `asdict(view.posting)`，原预留减 consumed_cents，状态依次为 PARTIAL、FILLED。其余投不动状态、留资或事实。五投均追加同事务 T4 审计，结果取本投 result。禁止释放、后补或重结。原单成交分支的 posting 仍指回首批。
- Bridge 按 `t4.part_callbacks(final_checkpoint=None)[n-1]` 取到达序对应的持久原回调，逐投独核原字节、号、位置和操作号。沿用 `ConsumptionAck` 全部字段。execution_id 取当投原成交键，重复投仍带原键，STATUS 明确为 None。源订单 ACK 在 S12 第 2 投也须独立消费确认。位置 8 不能区分 P1 与 PARTIAL。
- Relay 与 Bridge 均须使用适配后的联合独读，核当前已交收件、裁定、累计批次及逐笔 OMS 耗用。AckSender 仅领当前一槽。前投严格实返和接收端独立确收均齐才可续投。槽本身不证明发送或确收。仅 Core 的账务专项不向外发 ACK，OMS 保持 OPEN、留 100 USD，不能据此认定已联合核销。

联合用默认 `ledger_only=False`，独读用 `t4.observe(db, expected, final_checkpoint=tip)`，终检前省略 tip。它在同一截面按每次 T4 的状态、事实、审计和写入事务核完整前缀。OMS 原锚版本 5，末版 10。Relay 的旧单成交 settle、observe 和验收端 Confirmations._read 均不能直接复用于五投。Bridge 需适配 enroll、前缀独读和类型核对。原回调身份按源序、回调号、位置及原字节核验。消费确认使用该投 n、operation_id 和原收件 xid8。前槽未领时拒绝下一投。已领仍可能没有实返或确收，调用方必须另核。源件、游标、原槽或既往耗用缺失时停投保全，不重收、不重结、不另释。

独立账务专项显式选 `ledger_only=True`，绑定进初始游标，不能切换模式。全部槽保持未领，发送端拒绝。D1 和 D3 按成交键各借证券、贷现金一批，零费，无冲正、无汇兑。只有 Core 的账内剩余预留降至 0，OMS 仍为原 10000 分。测试依赖 #67 组合树，每节点单选独占新库和目录，沿用原隔离和监护前置。

```sh
python -m pytest 'tests/core/qa03_parts.py::test_five_persistent_deliveries[S11]' -vv -s -rs -p no:cacheprovider
```

|函数|独立参数及预期|
|---|---|
|`test_five_persistent_deliveries`|[S11]、[S12] 各五投、两批、五未领槽。源写者退出后复读，预期 900 USD、10 股，禁止第六投。|
|`test_position_eight_mismatch`|[3]、[5] 同位置 P1 与 PARTIAL 换件，收件前拒 T4_CALLBACK。|
|`test_prefix_lost_before_d3`|[slot]、[batch]、[mode] 分别拒 T4_PART_SLOT、T4_BATCH_TRANSACTION、T4_CURSOR。保留 2/2。|
|`test_joint_missing_spend_stops_ack`|联合模式错漏 OMS，T4_PART_REVISION 早于领槽及下投，保留已提交事实。|
|`test_second_batch_requires_original_operation`|S12 D3 误用 D2 操作号，T4_OPERATION，保留 3/2 和首批。|

限短期独占合成库、父进程独留原游标和单一发送入口。未覆盖共同回退或跨库原子性。回退先停写并保全源件、原游标、预留、槽及账审，另提反向 PR。无共享迁移。

## S24 原单分笔，先结 P1

限定 #92 联合树、同一次 SIMULATOR/A 和同一受信串行父进程。停用双开关。沿用 #68 的 T4、Cursor、View、Posting、ConsumptionAck。只在源修订 2 时构造，保留当时的三份原回调。未交原三件仍止于 T4_PART_PLAN，保留 #92 边界对照。

```python
t4 = T4(source.origin, plan.binding_hash, report, root, source.config, SESSIONS.get,
        source.cut.checkpoint, opening, "qa-p1", anchor, parts="S24",
        s24_callbacks=source.cut.callbacks)
view = t4.initialize(db)
```

|投次|源修订及回调总数|投递源序 / 位置|结果|本投核销分|账内 USD / 股 / 预留 USD|
|---|---|---|---|---|---|
|D1|2 / 3|2 / 8|BOOKED qa-p1|4000|960 / 4 / 60|
|仅追加撤单待定|3 / 4|暂不投|不裁定|0|960 / 4 / 60|
|D2|4 / 6|5 / 9|BOOKED qa-p2|6000|900 / 10 / 0|
|D3|4 / 6|4 / 8|STATUS CANCEL_PENDING|0|900 / 10 / 0|
|D4|4 / 6|3 / 8|STATUS PARTIAL|0|900 / 10 / 0|

- Relay 逐投独立提交 `pending = t4.receive(db, view.cursor, callback)`。在原 `store.locked(db, "T4")` 内 `view = t4.settle(tx.db, pending)`，仅按本投 `view.posting` 同事务追加 qa03_spend、扣减原预留和更新状态，后两投仅审计，禁止另释。异常穿出最外层。提交后新连 `t4.observe(reader, view.cursor)` 核原批、事务归属及全前缀。
- Bridge 按 `t4.part_callbacks()[n-1]` 对照独读原件。修订 2、3 仅返回 D1，修订 4 返回四投。沿用 `AckSender(connect, deliver).send(t4, pending)`，每投一槽，含原 n、op、收件 xid、原号和字节摘要，STATUS 的 execution_id 为 None。Relay 须另核实返及 Bridge 同投持久确收才推进，失联停步，禁重投重结。Core 仅核领槽，不能代证送达。
- D1 完成后才由调用方请求取消。每次追加立即独读并保留原检查点，分别在取消后、P2 后调用 `t4 = t4.advance_s24(db, view.cursor, source.cut.checkpoint)`，严格 2→3→4。修订 3 先复读留资再撮 P2。原游标不变，保留返回的新 T4。D4 后仅以 `t4.observe(reader, view.cursor, final_checkpoint=tip)` 核修订 5 的末屏障。
- 单独 Core 专项显式加 `ledger_only=True`，OMS 始终留 100 USD，槽未领，禁止发送。两批各借证券贷现金，零费、无冲正或汇兑。源库与账库之间无分布式事务，依赖独占和串行调用。缺原检查点或共同回退无法独证时停步。回退先停写保全源件、各版 T4、游标、账审与槽，再撤接线及本增量。
