## S26 源端观察接口

基于 #87 和 #100 联合树 `14b2c2f02637002a012c8c565d3e28e18fa71ae0`。受信串行父进程，每例独占新合成库及空目录。双关，NOT RUN，禁合。

Relay 在 `qa03_s26_csl.py` 的 S26 专口使用以下调用。保留 #100 的 `_binding`、`_reference`、原目录及首读核对。七例逐例独立登记，传实际变体原字节及本次已核的 `binding` 字典。只读提交和只读改权即使原字节相同，操作、变体和本次登记也不同。

```python
from backend.simulator import s26

# test_s26_csl, before the attempt and before opening the ledger observer
pin = s26.enroll(root, config, q.SESSIONS.get, "venue",
                 binding=binding, **_reference(origin))

# Cut.read_source, at INITIAL and AFTER_ATTEMPT, using the same pin
current = s26.read_ready(pin, config, q.SESSIONS.get, "oms",
                         binding=self.binding, **_reference(origin))
```

返回只用于观察的 `Observation`（保留 `root/run/database/intent/keys`）及原 #87 `ready.Cut`。不传入 Gateway，不创建 T2、决策、预留或写者。读证不调用业务解码，不代判权限或业务拒因。原始尝试仍走 #99 业务路径。保留 S16 的 `ready.enroll/read_ready`。

先记 `calls/submissions/writer`，再核 `entries/source` 及原目录。两路各新连只读，单路失证保留另一列。已确认正数或写者认领即 FAIL，叠加失证也不降级。未证列为 UNKNOWN，缺任一必证则 BLOCKED。保留首错，禁补建、重试或续行。

### 证据边界

- `_binding` 由调用方按原 I 与 v2 逐变体核定，在 INITIAL 和实际操作前后复比。本入口校验固定域、库的 13 项、四键、单项刺激、变体号、会话投影及输入摘要。两路在原登记事务内各存完整原字节、运行号和上下文摘要。只读时不筛行，核每路的原件、登记、全帧和头。换运行即使字节相同也不能交零。
- `Observation` 无提交入口，原 Gateway 和 #87 写者不接受该类型。合法写者仍需另外具备 #87 严格原件、已核 T2、原本地状态和独立权限。C 取实例锁前的 ENTERED，S 取绑定尝试的原 ACCEPTED 终局。认领本身报违规，不折算成 C 或 S。观察端无 T1 写入，不以登记结果替代本地拒因。
- 仅覆盖本次登记目录及已交截面。调用方留原 pin、目录身份和首读，须独立监护排除内存实例、另开目录、截面间变动或共同回退。两路非跨库原子快照，不能证明实际角色鉴权、L 或 O5。只读改权仍是原操作表未登记的本地拒绝。

### 精确节点

均为静态预期，依赖 #100 联合底本。隔离和监护齐备并获准后每次独占新库，单选 `python -m pytest 'tests/simulator/qa03_s26_source.py::<节点>' -vv -s -rs -p no:cacheprovider`。

```text
test_s26_actual_input[version]
test_s26_actual_input[currency]
test_s26_actual_input[precision]
test_s26_actual_input[unit]
test_s26_actual_input[research]
test_s26_actual_input[readonly-submit]
test_s26_actual_input[readonly-policy]
test_s26_bound_input
test_s26_same_bytes_different_operation
test_s26_unproved_lane[missing-C]
test_s26_unproved_lane[missing-S]
test_s26_unproved_lane[wrong-raw-C]
test_s26_unproved_lane[wrong-raw-S]
test_s26_unproved_lane[other-run-C]
test_s26_unproved_lane[other-run-S]
test_s26_positive_survives_loss[C]
test_s26_positive_survives_loss[S]
```

1. 前五件沿 #87 仍于建目录前拒绝。独立用 S26 开窗，实际 T1 依次核 VERSION_UNSUPPORTED、CURRENCY_MISMATCH、SCHEMA_INVALID、UNIT_INVALID、SCHEMA_INVALID。后两件分别经 T1 与未登记操作拒 FORBIDDEN。前后 C/S 预期 0/0。保持 #87 原九节点回归，见同目录 `qa03_ready.md`。
2. 用合法 I 替换研究变体即使重算摘要仍拒 S26_INPUT。换字节、库、键、域、操作或改旧会话拒 S26_REFERENCE。任一路缺库、换原件或换同文异次库，受影响列未知，另一列独读。
3. 末两例为独立违规对照，单用 #87 原有合法 T2 样例和严格 Registration 写入同一登记日志，不给七例构造票据。合法提交后丢 C 头仍见 S=1。无提交权限的调用在实例锁前已记 C，丢 S 头仍见 C=1。保留先前读数，两次判级均 FAIL。

回退先停 S26 调用方，封存原目录与读数，再撤本增量。S16 无存储迁移，不得把 S26 目录重用为 S16。
