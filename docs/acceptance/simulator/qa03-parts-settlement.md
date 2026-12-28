# S11 / S12 原预留分次耗用与逐投消费确认

**草稿禁合。监护前置未齐，以下节点均 NOT RUN。** [#67](qa03-s11-s12.md) 与 #68 `98e8ac274f99cc50be7eff6ad4066044894953ab` 的固定组合树为 `8b8ac07d1810ceec2f39f43abbb85674cba6cc53`。仅叠 #69 相对 #56 的增量及本分支相对 #67 的增量。[原表](README.md)、[v2 输入](../../../tests/acceptance/simulator/synthetic-inputs.json)及 #67 无 parts 对照不动。

## 判据

每节点独立新库和私有源目录。原 I 一次签发、预留 100 USD、一次提交并映射。父进程在映射后固定控制行版本与指纹，沿真实网关撮合 P1、P2，留存独读所得的五份原回调及完整检查点。下表的旧 ACK 是订单状态报，仍需单独的消费确认。

|案|源序与实到顺序|D1 / D3 新耗用（美分）|D2、D4、D5|
|---|---|---|---|
|S11|2、2、4、4、2，即 P1、P1、P2、P2、P1|4000 / 6000|DUPLICATE，保留原成交键|
|S12|4、1、2、5、3，即 P2、旧 ACK、P1、FILLED、旧 PARTIAL|6000 / 4000|STATUS，成交键为 None|

- 收件与结算分事务。父进程按投留存原收件游标、完整 xid8 和操作号。结算进程在最外层账户锁内复核历史，只有 D1、D3 的 BOOKED 允许按原成交键追加耗用。账批、裁定、OMS 核销和审计须同事务，锁持有至提交。D1 后为 PARTIAL，D3 后为 FILLED。其余投不改变状态、预留或账批。
- 写者退出后，新连在同一只读快照复核收件、账批、原预留及逐投审计。每次发送使用原槽。接收进程退出后，独读原回执并复比实返，发送成功标志必须为原生 True。按投次、源回调号、位置、原文摘要、原收件事务、操作号和裁定逐项核对。P1 和 PARTIAL 都在位置 8，不能互代。申请下一投前重读接收端完整前缀。任一缺证即停，禁止重发或重结。
- 五投后合读七流八页，源写者退出后凭原检查点及终检屏障复读。两案预期 C/S/L 为 1/1/2，900 USD、10 股、余留 0，原预留耗用两次、合计 10000 美分，另释零次。独立消费确收五份。
- D2 实收后，S11 错返同一回调的 D1 回执应拒 ACK_RETURN_MISMATCH，S12 丢返回应保留首错 PARTS_RETURN_LOST。两例独读仍见两份回执，只认可 D1 的完整交接。不得再收 D3，保留一批、一次耗用、零另释及 60 或 40 USD 预留。
- D3 回滚节点仅在独立测试库的审计插入处设约束，验证第二批和第二次耗用一起回滚。原队首仍为收件 3、裁定 2，只有前两槽，保留 D1 原批和耗用、PARTIAL 及原余留。不重新消费队首。
- Core 九节点覆盖独立账务、原件及缺证判据。联合节点沿用默认 `ledger_only=False`。另以 `ledger_only=True` 的真实 D1 收件核联合结算与独读均拒 OMS_SPEND_MISMATCH，OMS 留 100 USD，零账批、零耗用、零槽。独立账务结果不能代证 OMS 核销或接收端确收。

## 精确节点

仅在获批的[隔离 data 环境](../../operations/simulator/README.md)运行，每条单独用新库。双开关关闭，独立监护须从首次导入前覆盖父进程、网关、结算与接收进程到全树排空。前置未齐不建容器、不注入。

```sh
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_durable[S11]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_durable[S12]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_ack_stops_d3[S11-prior]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_ack_stops_d3[S12-lost]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_d3_joint_rollback[S11]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_d3_joint_rollback[S12]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_parts_settlement.py::test_parts_ledger_only_rejected' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_s11_s12.py::test_parts_t4_boundary[S11]' -vv -s -rs -p no:cacheprovider
python -m pytest 'tests/acceptance/simulator/qa03_s11_s12.py::test_parts_t4_boundary[S12]' -vv -s -rs -p no:cacheprovider
```

末两条沿用 #67。省略 parts 时五件应在建表前拒绝 T4_SOURCE，OMS 留 100 USD。新增七条以同版组合树为准。

限受信父进程、单入口、存活合成源与短期独占库。续投由验收入口串行控制，未证跨入口互斥、共同回退或断电。O5 双数 UNKNOWN，历史 FAIL 保留。回退先停投并保全原件、回执及游标，撤本增量，旧入口不得接管分笔库。无迁移。
