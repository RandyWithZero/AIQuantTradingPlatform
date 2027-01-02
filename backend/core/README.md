# CORE-01 模拟账本

每个实例仅用于独立的 SIMULATOR/A、LOCAL_SIM 实验。正常记账要求一笔已接受且已映射的订单，空账实例仅用于隔离回报。使用仓库根目录的 `contracts/v1/events.schema.json` 和 ADR 0001。入口见 `tests/core/conftest.py` 和 `tests/core/test_api.py`。只有进程内构造函数，无默认账户、授权、网络服务或发单入口。

## 接入

1. 可信本地适配器分别提供原始 OrderIntent、RiskDecision 的 UTF-8 JSON 字节、已核验的 Acceptance 和分币种期初现金。Acceptance 代表上游已确认的签发、消费、接受和映射事实。测试显式构造合成凭据，产品接入须从受信记录读取，禁止从回调或请求生成。两个开关都须显式为 false。
2. 用 `Ledger.consume(raw, source=..., callback_id=...)` 传入完整 ExecutionReport。来源与原始回调 ID 由适配器提供。未绑定输入只在独立隔离日志保留摘要和原因，不向账户暴露原文。不支持的消息需由上游隔离保留脱敏原件。
3. `create_app(ledger, resolve=..., record_access=...)` 注入可信会话解析器和独立访问审计。解析器对未知或失效的合成 Bearer 返回 None。禁止将请求头中的角色或账户映射为授予的权限。两个只读路由均要求同域，拒绝查询参数和重复身份，越权统一 403，历史不一致返回 503。

|GET 路径|角色与权限|结果|
|---|---|---|
|`/v1/SIMULATOR/accounts/A`|VIEWER 或 AUDITOR 且有 account:read|分币现金、USD 可用和预留、SYNTH 持仓、批数及冻结原因|
|`/v1/SIMULATOR/accounts/A/audit`|AUDITOR 且有 audit:read|投递裁定、成交分录和首个对账差异，按提交顺序|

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
