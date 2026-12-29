## 个人版账本接线 v1

沿 Relay `4052827d`，仅限双关的本地 SIMULATOR/A、LOCAL_SIM 合成股票。模块 `backend.core.personal` 使用 Relay 的同一个 SQLite 连接，写入前由 Relay 开启 `BEGIN IMMEDIATE`，异常回滚并转 REVIEW。Core 不开第二个账户文件，不提交或确认回调。

- 仅在新库调用 `initialize(db)`，存入两币各 1000000 分的期初。已有库启动先 `snapshot(db)` 核对原单、成交和余额，缺表或无法核对即停，禁止用新开账恢复。
- 已核接受、映射、原回调和风控凭据后，在同一事务中调用 `post(db, fill)` 并保存订单结果。fill 为字典，字段严格为 strategy、route、currency、order_id、execution_id、at、qty、price_minor、fee_minor。时间为 UTC 毫秒 Z，金额只用原币整数分，US-S 对 USD，HK-S 对 HKD。首段仅 BUY 全成。新成交返回 `BOOKED`，原件重投返回 `DUPLICATE`，同成交键异文或同订单第二笔成交报错。拒单不调用 post。
- 逐个行情点（包括 HOLD）调用 `mark(db, {"route": route, "at": at, "price_minor": price})`。同刻先记成交、再标价，缺价传 None。成交点按成交价估值，后续行情更新估值。若只接 post，则统计止于成交点，不能作最新行情估值。
- `snapshot(db)` 返回 accounts、fills、metrics 数组。账户含 currency、cash_minor、shares。指标逐 strategy、currency 给 net_minor、return_bps、fees_minor、win_rate_bps、max_drawdown_bps，比例为整数基点。未平仓不算胜负，首段无完整平仓时胜率为 null。持仓缺价时净盈亏、收益率及全程最大回撤缺证。禁止用 0 替代 null。
