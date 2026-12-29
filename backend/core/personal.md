## 个人版账本接线 v1

沿 Relay `4052827d`，仅限双关的本地 SIMULATOR/A、LOCAL_SIM 合成股票。模块 `backend.core.personal` 使用 Relay 的同一个 SQLite 连接，写入前由 Relay 开启 `BEGIN IMMEDIATE`，异常回滚并转 REVIEW。Core 不开第二个账户文件，不提交或确认回调。

- 仅在新库调用 `initialize(db)`，存入两币各 1000000 分的期初。已有库启动先 `snapshot(db)` 核对原单、成交和余额，缺表或无法核对即停，禁止用新开账恢复。
- 已核接受、映射、原回调和风控凭据后，在同一事务中调用 `post(db, fill)` 并保存订单结果。fill 为字典，字段严格为 strategy、route、currency、order_id、execution_id、at、qty、price_minor、fee_minor。时间为 UTC 毫秒 Z，金额只用原币整数分，US-S 对 USD，HK-S 对 HKD。首段仅 BUY 全成。新成交返回 `BOOKED`，原件重投返回 `DUPLICATE`，同成交键异文或同订单第二笔成交报错。拒单不调用 post。
- 逐个行情点（包括 HOLD）调用 `mark(db, {"route": route, "at": at, "price_minor": price})`。同刻先记成交、再标价，缺价传 None。成交点按成交价估值，后续行情更新估值。若只接 post，则统计止于成交点，不能作最新行情估值。
- `snapshot(db)` 返回 accounts、fills、metrics 数组。账户含 currency、cash_minor、shares。指标逐 strategy、currency 给 net_minor、return_bps、fees_minor、win_rate_bps、max_drawdown_bps，比例为整数基点。未平仓不算胜负，首段无完整平仓时胜率为 null。持仓缺价时净盈亏、收益率及全程最大回撤缺证。禁止用 0 替代 null。

### 对账口径和手算样例

`core_book` 固定期初、版本和链尾。`core_journal` 每行将规范化输入、成交键、订单号、原币分录与审计摘要一起存储。沿用 Core 的严格整数解码。成交键在整个 SIMULATOR/A/LOCAL_SIM 内唯一，策略和币种均不能让同号再扣。借证券成本和费用、贷现金，逐行复算股数、余额、费用与摘要。更正及冲正不在本版入口内，保留原行，交 REVIEW。成交来源、风险许可、原回调与对账快照须由受信 OMS 在本地验证，不能将前端输入直传 post。没有汇率和汇率时点，不合计两币。

同币多策略共用资金。策略净盈亏等于本策略股数乘当前估值价减累计买入金额及费用。收益率为对该币期初资金的贡献，最大回撤取期初资金加本策略净盈亏的历史峰谷跌幅，峰值从期初起算。各点用整数分及精确分数，输出比例四舍六入、五取偶到整数基点。持仓遇到明确缺价，重新有价后可恢复当点净盈亏和收益率，全期回撤仍为 null。只统计已经落库的点，调用方须核行情无漏点。只适用于每币一种合成股票、单进程短样本。逐行重放不能识别整库和链尾同步回退。

手算示例为期初 1000000 美分，买入 100 股，每股 1000 美分，费用 100 美分。现金 899900，美股升到 1100 再跌到 900 时，该策略权益从 1009900 降至 989900，净盈亏 −10100，收益率 −101 bp，最大回撤 198 bp。无平仓，胜率为空。拒单只记录订单原因，后续行情可以改变浮盈，不得扣款。

### 验证与回退

仅在指定隔离、监护和批准齐备后使用。Core 专项命令为 `python -B -m pytest tests/core/test_personal_ledger.py -q -p no:cacheprovider`。合版由 Relay 按 `python -B -m backend.personal --db /work/demo.sqlite3` 启动。仅模块分支没有集成服务。拒单、急停及重启核单由集成验收覆盖。回退先暂停、保留数据库及原件、核清未决，再逆撤调用和本模块。不得把缺表或旧版读取失败当成新账户。
