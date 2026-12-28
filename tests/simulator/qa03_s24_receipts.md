## S24 四投消费回执

仅限 #93 联合树 `73e406618642b2cedbefaad0c84986d1d561125e` 和独占合成实验。使用 `backend.simulator.consumption` 的原接口。双关，监护未齐，NOT RUN，草稿禁合。

1. 取 #93 的联合 T4，固定 `parts="S24", ledger_only=False, s24_callbacks=source.cut.callbacks`。修订 2 只有 ACK、P1、PARTIAL。初始化后仅一次 `enroll(connect, t4, view.cursor)`，保留空前缀 `kept = ()`。不传原三件仍由 #93 在建表前拒绝。
2. 逐投持有原 `pending = t4.receive(db, view.cursor, callback)`。联合结算提交后，新连独读原账批、原键耗用和审计。调用 `box = Receiver(connect, t4, pending, kept)`，`attempt = AckSender(connect, box.deliver).send(t4, pending)`。另取 `rows = box.read()`，核 `rows[:-1] == kept` 和 `check_return(attempt, rows[-1])`，再交接 `kept = rows`。丢返回只查已交事实，保留首错，禁止重发、重结、撤单或续投。
3. D1 原账批、OMS 耗用和确收均已核符才调取消。取消后、P2 后分别 `t4 = t4.advance_s24(db, view.cursor, source.cut.checkpoint)`。每次都用**推进后的 T4、原 D1 pending、已核 kept** 做 `Receiver(connect, t4, pending, kept).read() == kept`，前后使用同一登记。修订 3 只读 D1，不能补送。每一后继投前再独读上一投前缀。
4. D4 后用原 `pending` 和四件 `kept` 调 `Receiver(connect, t4, pending, kept, final_checkpoint=tip).read()`，只核修订 5 的 W11 末屏障，禁止在屏障后补写。旧回执始终按原投次、原序、原号、位置、原字节、收件 xid、操作号、领槽 xid 和原裁定复比。

| 投次 | 确收时源修订 | 源序 / 位置 | 消息与 execution_id | 同笔耗用分 |
|---|---|---|---|---|
| D1 | 2 | 2 / 8 | BOOKED qa-p1 | 4000 |
| D2 | 4 | 5 / 9 | BOOKED qa-p2 | 6000 |
| D3 | 4 | 4 / 8 | STATUS CANCEL_PENDING，None | 0 |
| D4 | 4 | 3 / 8 | STATUS PARTIAL，None | 0 |

`tests/acceptance/simulator/qa03_confirmation.py` 现有五件断言只适用 S11/S12。S24 由 Relay 单独保存修订 2 首件和扩展后四投计划，勿重登或预撮。接收方不写 OMS，也不代证跨库原子性、共同回退或外部监护。
