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
