## S16 H2 未领取的 C 和 S

仅供 #75 的两个 H2 节点，比较父 #73，调用方按 #75 组合树对接。每节点一套独占合成库、进程和本地目录。原双关、独立监护、隔离和审批要求不变。以下节点均 **NOT RUN**。

### Relay 接点

1. 在 `qa03_s15._expiry` 的 `_start` 后、建 T4 空表及 `_intake` 前调用 `from tests.simulator.qa03_unclaimed import SourceWindow` 和 `source = SourceWindow(db, origin, root, fixture)`。构造时重核初态并取得 INITIAL。登记原 13 列库身份、域和世代、原 I 字节、事件号、决策号、授权号和预留号。保留同一父进程的登记、目录和首读，禁止补建。接着创建 Core 的 BatchWindow。
2. 在 T1 已交、H2 READY、账户锁内紧邻 `confirm_expired` 前、拒领或清理返回后、cleanup 与新连 reread 各取 `source.observe(origin, stage)`。仅原始前缀未动且两路新连齐证时返回 `dict(C=0, S=0)`。保留 `source.history` 与逐步 `S16_SOURCE`，用实返替代 `_result` 的 C/S 默认值。L 取 Core 独读。失败立即保全，不补测、不清理。
3. H2 这两案的 `_unused`、`_no_dispatch` 不能再要求目录或表不存在。SourceWindow 核独占父目录只有原 root，核父目录和 root 的设备号与 inode。配合 Core 的本地五表检查、独读和原 OMS 校验，保留未领取、冻结、原预留和一次释放判据。S15 和 S16 入口过期路径保持原样。
4. 登记只建源日志及其调用记录。无 T2 时严禁创建网关或探发。若实际发生派发，唯一写口必须使用同一 `Gateway(..., source_dir=source.pin)`，原目录路径直接开第二写者会被拒绝。只有已核的真实原 T2 能一次认领原目录。任一认领已与未领取前提冲突，另报 writer，不折算成 C 或 S。

### 证据与停止

- `backend.simulator.ready.enroll` 复用 control 权限，`read_ready` 复用 read 权限。C 在原 submit 实例锁前单独持久记录每次 ENTERED，含拒绝及显式再调。S 从实际源库全帧及独立检查点核原 OUTCOME。已接受后业务拒绝仍计 S，封存不计。两路均有原库登记及独立头，读口不建库、不按候选值筛行。
- 原键、环境或权限不符在读前停。缺表、换库或失头的列为 None，禁止填零。确认有调用、提交或原写者已认领时保留 FAIL，即使另一列丢失。其余缺证报 BLOCKED。前置失败不可用后续零值覆盖。
- 只覆盖此登记的真实本地入口，依赖独占串行执行和外部监护排除另开目录、内存网关、旁路与共同回退。两个只读事务不构成跨库原子快照。缺独立覆盖不能据此放行。无写 `cleanup.transaction` 单列 UNKNOWN，本读口不证明瞬时写删、OMS 物理无写、L 或 O5。

### 精确节点

仅在前置齐备并获准后逐节点使用 `python -m pytest '<节点>' -vv -s -rs -p no:cacheprovider`。首个节点依赖 #75 组合，只到真实 READY。其余仅为源模块对照，最后两项复用原独立 T2 样例，与未领取场景隔离。

```text
tests/simulator/qa03_unclaimed.py::test_s16_initial_to_ready
tests/simulator/qa03_ready.py::test_unclaimed_new_connections
tests/simulator/qa03_ready.py::test_reference_and_authority
tests/simulator/qa03_ready.py::test_other_empty_store[C]
tests/simulator/qa03_ready.py::test_other_empty_store[S]
tests/simulator/qa03_ready.py::test_missing_table_is_unknown[C]
tests/simulator/qa03_ready.py::test_missing_table_is_unknown[S]
tests/simulator/qa03_ready.py::test_seen_violation_survives_loss[denied]
tests/simulator/qa03_ready.py::test_seen_violation_survives_loss[reject]
```

回退先停节点，保全原目录、首读、拒因和预留，逆序撤调用方与本增量。普通写者及旧源库无需迁移。
