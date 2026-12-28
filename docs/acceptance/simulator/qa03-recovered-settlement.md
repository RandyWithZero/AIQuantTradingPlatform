# S07 / S08 恢复映射后的持久结算

**草稿禁合，五个新增节点及两个已有对照均 NOT RUN。** 以 [#61](qa03-s07-s08.md) `f0e3dc5e90c327f3a995e0032279ceaad8dff6d3` 的组合树 `3593083de5c01d8912d0c8ad6be7e86c67e58f2a` 加 #62 `9dca60b64da3da38370c5dfbedb6c4192b315483` 相对 #54 的增量，得到 `229f6dfac94677e0c430de0b2d52fd6689007444`。在此树单套本验收增量。集中复核另叠 #63 `935621782a67a0df0c216f8cd9d1a40fedf69bbe` 相对 #61 的跨入口保护一次。各草稿独立保留。

仅在获批的[隔离 data 环境](../../operations/simulator/README.md)逐节点运行。每次使用空库与独占临时盘，SIMULATOR/A，双开关 false。首次导入前至全树排空的独立监护须覆盖恢复、结算和消费 ACK 所有进程。前置不齐不建容器、不注入。

## 复核路径

1. [原表](README.md)与[输入](../../../tests/acceptance/simulator/synthetic-inputs.json)不变。复用 #62 的 `tests/core/qa03_recovery.py::original`，只投影一次 I，沿用 #61 的 CALL 回滚、S07 原键重放或 S08 原会话退出及重启。父进程的 `Capture.send` 在两次 H7 发送前各独取一次版本 4 的 xmin 和指纹，保留该次实际传输摘要及原检查点。两次归属须相同。缺页或错摘要时保持 UNKNOWN、冻结、留 100 USD。完整七流验证后才写 T3。保留 CALL 原事务号与 T3 提交号，不能从末件倒推首件。
2. S07 的源 FILLED 在位置 9，位置 10、11 为 H7 屏障。S08 查回 OPEN 后才撮合，FILLED 在 11。向原 T4 显传恢复证明，保持账户冻结。每投保留独立收件游标、完整 xid8 序列和操作号。收件后先独读账态不变。结算子进程退出后只读查证，核原账批、OMS 耗用、首投裁定及审计四行 xmin 一致，原尝试、预留号和成交键相符。
3. D1 应为 BOOKED，现金减少 100 USD、持仓增加 10 股、原预留耗用 100 USD。消费 ACK 接收进程退出后，以原游标新连独读，逐项核实返与回执的类型和值。S07 仅此后才再次取原序号 2 的 E1。D2 应为 DUPLICATE，有独立收件、裁定和消费 ACK，原账批与核销行版本保持，现金、股、留资、批数差分全零。
4. 成功路径在位置 12 追加终检屏障，按原引用独读源、账、OMS 及消费 ACK 前缀。预期 C/S/L 为 1/1/1，900 USD、10 股、余留 0，核销 1、另释 0。原单接受 ACK 与消费 ACK 分开核。三个 D1 反例分别止于 `ACK_UNCONFIRMED`、原 `ACK_RETURN_LOST`、`ACK_RETURN_MISMATCH`。已交账批及核销保留，不取迟到件、不补发、不重结、不加终检屏障。

## 精确节点

```sh
python -m pytest 'tests/acceptance/simulator/qa03_recovered_settlement.py::test_recovered_order_settles_once[S07]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovered_settlement.py::test_recovered_order_settles_once[S08]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovered_settlement.py::test_s07_d1_ack_stops_late_e1[return-only]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovered_settlement.py::test_s07_d1_ack_stops_late_e1[lost]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_recovered_settlement.py::test_s07_d1_ack_stops_late_e1[wrong-type]' -vv -s -rs -p no:cacheprovider
python -m pytest tests/acceptance/simulator/qa03_s07_s08.py::test_s07_t4_boundary -vv -s -rs -p no:cacheprovider
python -m pytest tests/acceptance/simulator/qa03_s07_s08.py::test_s08_t4_boundary -vv -s -rs -p no:cacheprovider
```

最后两项仍要求无 proof 时在建表前拒 `T4_ORIGINAL_TRANSACTION`。本组只覆盖父进程留证、单一存活源和短期独占库。共同回退、断电及外部并发写入未证，O5 双数 UNKNOWN，历史 FAIL 保留。回退先停节点，保全游标、原档和审计，再单撤本增量，无迁移。
