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

### 精确节点与首停

均为静态预期，NOT RUN。节点前缀为 `tests/simulator/qa03_s24_receipts.py::`。首项仅需 #93 联合树叠本增量。其余 14 项须加 Relay 同事务核销。未接时在 D1 收件后由 `_settle_parts` 拒 `OMS_SPEND_MISMATCH`，无账批、耗用或确收，未撤单。保留 #92 未传首件的 `test_s24_t4_prefix_boundary` 及 S11/S12 原专项。

```text
test_s24_enroll_original_three
test_s24_four_confirmations
test_s24_changed_d1_prefix[r3-prefix]
test_s24_changed_d1_prefix[r4-prefix]
test_s24_changed_d1_prefix[r3-missing]
test_s24_changed_d1_prefix[r4-send]
test_s24_stop_on_ack[d1-partial-raw]
test_s24_stop_on_ack[d3-partial-id]
test_s24_stop_on_ack[d3-partial-raw]
test_s24_stop_on_ack[d4-cancel-id]
test_s24_stop_on_ack[d4-cancel-raw]
test_s24_stop_on_ack[d1-lost]
test_s24_stop_on_ack[d2-lost]
test_s24_stop_on_ack[d3-lost]
test_s24_stop_on_ack[d4-lost]
```

- 登记时拒账本单测模式和首件错序。正常路径在修订 3、4 复读 D1，在 W11 复读四件。屏障后拒写。
- 推进后替换或遗失已留 D1 拒 `ACK_PREFIX`，补送旧件拒 `ACK_S24_PHASE`。保留首批和原耗用。修订 4 已有 P2 源成交，此时 D2 尚未收件。
- 同位置换号或换原文摘要拒 `ACK_BINDING`，独读缺本投拒 `ACK_UNCONFIRMED`。保留原已交账、已领槽及此前确收。
- 各投确收后丢返回保留 `ACK_RETURN_LOST`，独读见本投，实返核对仍拒 `ACK_NOT_RETURNED`。D1 不撤单，后续不再投，D4 不进末屏障。

回退先停联合入口并封存原件，撤 Relay 接线后撤本增量。无存储迁移，旧读者不可接管 S24 实验。
