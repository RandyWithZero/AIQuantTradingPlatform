# S07 / S08 单订单写入口与恢复窗口

**草稿禁合，9 节点 NOT RUN。** 固定 [#63](qa03-recovery-window.md) `935621782a67a0df0c216f8cd9d1a40fedf69bbe`。集中复核在含 #62、#63、#64 的 `7993db6d5e63530d7c7d5ce9069a178d58b94b91` 单套本增量。原表、输入、原八个风控对照及持久结算分支不变。

## 共同账户与首个断点

单订单 `Orders.intake` 与原 I 在每个窗口中共用同库、同 schema、同一行 `oms_control(SIMULATOR,A)` 和同一份事实及审计。原 `_paired` 只认 `origin`，遇 v1 的 `originals` 与 `work` 会按孤立收件处理。随后 `hold` 在先设冻结位后读取扁平尝试中不存在的 `value`，可能写入 `INVALID_INPUT`，污染恢复前缀。

本增量仅在 `store.locked` 取锁并验完整性后拒绝另一格式占用的单订单槽。见 `originals` 且无 `origin` 即退出竞争事务，再返回既有 `ACCOUNT_BUSY`。即便后续已映射，该槽也不向另一格式开放。未把 v1 订单转换成股票订单，未改变原生重放、冲突、审批、风控、双市场路由或存储契约。

## 判据

- 先单跑空闲正控。每个节点均用 US-S 同一份 1 股买入请求，限价 1000 美分，时刻为 2026-01-05 14:30 UTC。原文摘要固定为 `42e102981b2285cf7e9ab442805a87184f584158234680c3349919ed43488296`。沿用本地 Trial 的独立合成审批，预留 1000 分。两处均先核行情与审批有效，再由独立进程实调一次 `Orders.intake`。正控若未落库，窗口拒绝不能证明这份请求可写。
- 父进程只锁目标账户行。独立连接核库代、表 OID、竞争 PID 与启动时间，要求竞争进程持有该表的 RowShareLock 且正等待父事务号。四秒内未见锁等待即失败。放锁后才收实返。正控须为 CREATED，写者退出后新连核 PENDING、预留 10 USD、原文及审批、唯一待发和 T1 审计同笔提交。
- S07 丢 ACK 与 S08 映射前退出均须核原 CALL 已回滚。RECOVER 尚未启动，版本 3 未冻结。竞争请求的意图号和键与原单不同，必须拒忙。新连复核原版本、指纹、行归属、原授权已耗、唯一预留 100 USD、原尝试与待发不变。无核销或另释。竞争入口不调源，原网关调用与提交仍各一次。新增预留、尝试、提交各零。
- intact 随后才进入 RECOVER。其余三项分别缺交接、检查点或源档，恢复进程停止后在仍失证的状态再测一次。沿用 #63 的原件复位和计数复查。缺档期间无连续源观测。结论仅限这两个入口、独占合成库及受信观察进程，不能证明其他入口、直接写库、共同回退或跨进程连续互斥。

## 精确节点

仅在获批的[隔离 data 环境](../../operations/simulator/README.md)内逐条运行，每条使用独立新库与独占临时盘。双开关关闭。独立监护覆盖首次导入前至全树排空。前置缺失不建容器、不注入，O5 两数 UNKNOWN，历史 FAIL 保留。

```sh
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_one_share_intake_commits_when_idle' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s07_orders_intake_blocks_new_intent[intact]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s07_orders_intake_blocks_new_intent[handoff]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s07_orders_intake_blocks_new_intent[checkpoint.db]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s07_orders_intake_blocks_new_intent[source.db]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s08_orders_intake_blocks_new_intent[intact]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s08_orders_intake_blocks_new_intent[handoff]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s08_orders_intake_blocks_new_intent[checkpoint.db]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_orders_intake.py::test_s08_orders_intake_blocks_new_intent[source.db]' -vv -s -rs -p no:cacheprovider
```

回退先停两入口并保全原库、源档、游标和审计，再单撤此增量。原未决单仍须隔离，禁止盲重发。
