# SIM-02 美港股票合成网关

仅在一个进程中回放一个已消费尝试。固定 SIMULATOR/A、双开关 false、合成股票 BUY LIMIT DAY、初始零股、无费用。两个实验之间没有共享订单、持仓或持久化。禁止将 v2 输入送往 v1，禁止用重建实例恢复未决订单。

## 输入与权限

可执行样例见 `tests/simulator_markets/test_sim02_gateway.py` 的 `inputs` 和 `test_lost_ack_has_same_source_bytes_as_normal`。本地驱动器独立选择 Config.route，提供原 Order、Grant、Review 和只读无重入的 resolve。调用者只能提交原 Order。所有输入都是固定合成数据，禁止从客户端请求签发或推测证明。

- Config 先核环境、账户及开关，只认 US-S 和 HK-S。US-C、US-P、HK-C、HK-P 在构造前检查阶段拒绝，股票路由下的期权快照也拒绝。无期权执行器。
- Order 包含原引用、路由、DATA-02 原始字节、股数、手数和每股限价分。用 [ADR 0003](../../../docs/adr/0003-market-snapshots.md) 规则核对报价、场所、日历、六处引用和时段。模拟指令与快照中的 BUY、数量、手数、限价必须逐项相同。原始双边报价与限价独立，成交由可信驱动器按限价和档位单独注入。
- Order.digest 对原始行情先取 SHA-256，再对全部订单字段、域和指令按键排序的紧凑 JSON 取 SHA-256。Grant 将原订单摘要和授权、预留、尝试、持有人、租约及版本绑定。Review 须独立给出 Grant 全量摘要、当前时钟、世代、风险版本、消费及预留归属、限额、授权和健康结论。摘要只比对内容。此处信任合成驱动器，尚未接入 RISK-02 或持久事务。
- resolve(session) 返回 (environment, account_id, route, principal, frozenset(actions)) 或 None。read、submit、cancel 和 control 分开。submit 必须为原持有人。只有驱动器可获 control。用 refresh 在同一实例锁内发布时钟和证明变化。时间为 UTC 毫秒 Z，固定时钟仅随驱动器更新。签发时、入口、preflight 和首次 submit 分别核对适用输入。5000 ms 起行情过期，到期或租约截止等号拒绝。已鉴权的刷新失败永久阻止本尝试新增提交。成功刷新不能解封。

## 事件与恢复

1. 原尝试只调用一次 submit。ACK 是源端接受，REJECT 注入产生唯一 SIM_REJECT 业务响应。入口拒绝不生成订单。显式重复同单返回原响应，改键或改载荷拒绝。LOSE_ACK 在保存 ACK 后断开，OMS 应冻结未决，只用原实例 reconnect 和原引用 query，不得重发。
2. 控制端用 match 注入单笔成交，断线期间仍可注入。execution_id 相同且内容相同只返回原字节，内容冲突拒绝。cancel 产生 CANCEL_PENDING，confirm_cancel 才产生 CANCELLED，确认前允许成交。全成后不可撤销。撤权不会删除已有事实。时钟缺失或倒退时暂停产生新回调，保留历史查询。
3. query 返回原 Order、按源序排列的原始 JSON 回调字节和该订单累计成交股数。每条含序号、回调 ID、订单与行情摘要、原引用、追踪、市场绑定和发生时间。STATUS 无经济增量。只有 FILL 的 qty_delta 为新增股数，lots 为本次手数，gross_minor = qty_delta × price_minor，币种与报价单位见 binding。以来源、域、合约、订单和 execution_id 关联成交，禁止按同码或单独按序号归并。
4. replay 的序号元组从 1 开始，可模拟乱序和重复。complete 仅核对非空当前截面的全部原件，旧截面、缺项、错序和异绑定均不能证明当前完整。空结果、业务拒绝、断线或历史记录均不能作为重发、换键、补账或释放理由。该查询未实现跨进程日志或 OMS 的 H7 分页。无账本写入和账户级对账。

## 固定向量与核对

使用 `contracts/market-v2/examples.json`、`tests/data/market_quotes.json` 的 books 和 sessions。以下为 2026-03-09 的合成设定。

|ID|日历与时刻 UTC|订单|单笔示例|
|---|---|---|---|
|D2-US-S-dst|US-EQ us-eq-2 13:30|10 手 10 股，每股 1000 美分|4 股 × 999 = 3996 美分|
|D2-HK-S-reopen|HK-EQ hk-eq-2 05:00|2 手 200 股，每股 2000 港分|100 股 × 1995 = 199500 港分|
|D2-HK-S-lunch / am-to-pm|HK-EQ hk-eq-2 04:00 / 05:00|午休或跨段旧价|SESSION_CLOSED，无提交|

在指定隔离环境按 [Ops 说明](../../../docs/operations/simulator/README.md) 设置节点、离线依赖及提交版本。第二条输出 SIM02 样例、路由、日历、时钟、预期及实测首码。

```sh
ops/simulator/run.sh data python -m pytest tests/simulator_markets -vv -rs -p no:cacheprovider
ops/simulator/run.sh data python -m pytest tests/simulator_markets -q -s -p no:cacheprovider
```

回退时停新增写入，冻结未决，在关闭进程前保全原始行情、授权、尝试、响应与成交证据，另提独立复核的回退 PR。
