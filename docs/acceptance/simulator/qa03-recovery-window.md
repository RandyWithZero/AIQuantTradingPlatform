# S07 / S08 从 CALL 回滚到 RECOVER 的独立入口

**草稿禁合，八节点 NOT RUN。** 比较基线 [#61](qa03-s07-s08.md) 为 `f0e3dc5e90c327f3a995e0032279ceaad8dff6d3`，在固定组合树 `3593083de5c01d8912d0c8ad6be7e86c67e58f2a` 单套本增量。保留原表、输入及 Core 在用基线。仅限获批的[隔离 data 环境](../../operations/simulator/README.md)，SIMULATOR/A，双开关 false。每节点独立新库、独占临时盘。独立监护从首次导入前覆盖父进程、原 OMS、每代重启和竞争进程至全树排空。前置不齐不建容器、不注入。

## 准入位置

原版 T1 夹具先断言空库，无法以此证明账户拒绝。原风控允许对已计入敞口的 ATTEMPTED 继续做额度评估。OMS 在同一账户事务内按 K、I 双读，两键均无原件时由 `Locked.require_new_intent` 检查已提交的账户和事实。未冻结但已尝试且未映射，拒 `ACCOUNT_BUSY`。冻结则拒 `ACCOUNT_FROZEN`。命中原键时仍走既有重放或冲突判据。不改风险合同、存储结构、T2、CALL 或 Core。

- 原 I 占 10 股、100 USD。另造独立合成信号和意图，使用新 K、I、四个 UUID 及重算摘要。新增 1 股，目标共 11 股，按原限额 12 股、120 USD 校验。为隔离拒因，独立入口健康，使用同一初始时钟和实际报价，带入原预留及 ATTEMPTED。锁内先核双键空、纯 `plan_t1` 通过及 1000 分候选预留绑定。该对照不落库、不发单，只证风控可受理。空库断言、无效输入、超限均不得算作命中。
- S07 原网关已接受、丢 ACK。S08 原 OMS 已收 ACK，映射前中断并核原会话消失。两案先核 CALL 原 xid8 已回滚，恢复端在等待检查点处停住。另起进程和连接走实际 `q.issue`。父进程核其会话及活跃 xid8 后放行。须在开新预留前明确拒绝，竞争事务回滚。再次新连复比版本 3、控制行 xmin 和指纹、原事实及各笔事务归属。此时 frozen 仍为 false，尚无 RECOVER 审计。
- 逐次核原 T1 预留、唯一待发和原 T2 尝试，原授权已由该尝试占用。预留 100 USD、无映射、无另释、无核销。新增预留和尝试分别为零。核唯一网关的 C/S 仍为 1/1、原调用结果和唯一原 ACK 检查点一致，不补发。

|参数|首轮已拒后才进入的分支|
|---|---|
|intact|交原检查点。RECOVER 可提交，再走 #61 的坏 H7 停写对照，独读版本 4。|
|handoff|仅缺检查点交接值，返回 MISSING_CHECKPOINT，未开启 RECOVER。此项不模拟真实管道断连。|
|checkpoint.db|暂移原检查点文件，RECOVER 只读打开失败，事务退出。|
|source.db|暂移源原档，保留原检查点，RECOVER 只读打开失败，事务退出。|

后三项均须在仍失证、版本 3 时再由新进程尝试同一不同键请求，复核同一拒因和零新增。文件缺失期间不读网关计数。进程退出后只把原文件移回，核同一设备及 inode，再读原实例计数和独立源前缀。未补造、重试或推进恢复。证据限本试验的独占实例及同一 OMS 准入路径，不能证明绕开 OMS 的写入、共享权限下的共同回退或连续外部监护。原持久 T4 阻断、O5 双数 UNKNOWN、历史 FAIL 保留。

## 精确节点

```sh
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s07_ack_lost_blocks_new_intent[intact]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s07_ack_lost_blocks_new_intent[handoff]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s07_ack_lost_blocks_new_intent[checkpoint.db]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s07_ack_lost_blocks_new_intent[source.db]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s08_ack_crash_blocks_new_intent[intact]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s08_ack_crash_blocks_new_intent[handoff]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s08_ack_crash_blocks_new_intent[checkpoint.db]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovery_window.py::test_s08_ack_crash_blocks_new_intent[source.db]' -vv -s -rs -p no:cacheprovider
```

回退先停新风险入口和节点，保全原库、检查点及日志，再撤本增量回 #61。未决尝试不得因回退恢复派发。
