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
