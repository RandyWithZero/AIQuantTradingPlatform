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

## SIM-03 同源接受日志

`journal.Source` 在一个本地进程内管理 SIMULATOR/A/LOCAL_SIM 的原实例与固定世代。每市场最多一笔，按引用保存独立日志。只接收已知美港股票和合成时钟，双开关关闭。每个场景使用新源。单笔 OMS 各有自己的工作记录，成交号在整个源内唯一。原始回调保留 `source=SIM-02`。LOCAL_SIM 的归属来自源对象，业务消息无权设置。

### 受信接入

1. 仅可信协调器持有 Source 及撮合控制权。用 `Source(generation, bindings, read, clock)` 构造并固定到 OMS。每个 `handoff.Binding(config, order, request, fault)` 独立固定市场和原文。fault 可选 LOSE_ACK 或 REJECT。源生成实例 ID。先锁账户，再锁 `source.lock`，持锁至本地事务结束。控制器不得重入写操作，跨进程丢失实例须停查转人工。
2. 将 `source` 直接传给 `backend.oms.stock.Orders`。只有 T2 胜者调用 `submit(ticket, guard)`。每引用仅一次尝试，失败也不重试。源在同一把锁内调用 guard 一次，随后调用独立的 `read(ref)` 和 `clock(ref)`。两者由可信驱动器绑定，业务参数不能提供读者、签发或控制权限。
3. `read` 仅在本次 H3 成功后提供 `Handoff`。取原库已提交的 origin、work、attempt（含 value、hash、instance）、consumption 和控制行 state。另取原签发的最新 Observation、四摘要 hashes（quote、risk、oms、order）、Grant 和当次 Review。来源须各自验证历史、当前策略版本、权限、持仓与时钟。源交叉核对四原像、原 ticket、额度、租约、持有人、消费、实例、世代和重读结果。合成测试用 #15 MarketGate 实际 ENTRY、CALL 和重复核验结果，由实验签发器提供独立 ID，以第二连接读 #17 已提交事实。新版持久签发及跨模块总账由后续联测验证。
4. BOUND、ORIGIN、ATTEMPT、CONSUMED、GRANT、REVIEW 在各项核验成功时顺序记录，MARKER 的 identity 含步骤及所核原像摘要，content 为空。核验未通过不发布。接受记录位置由前缀长度递增至 7，单号为 Grant 摘要。先构造映射，再在同锁发布原始响应与日志。ACK 的 sequence=1，仅供提示。SIM_REJECT 保留原件，无接受映射。LOSE_ACK 在发布后断开该引用，只能从原实例 reconnect(ref) 后读回。
5. `match(ref, execution_id, qty, price_minor)` 保留原始字节并记录单笔增量，允许在断线及撤中撮合。沿用 SIM-02 的固定 Review 时刻。回放同号同内容只返回原件，跨单复用 X1 拒绝。cancel 和 confirm_cancel 之间仍按 OPEN 核余量，原始 CANCEL_PENDING 单独保留。原始事件和日志经私有副本一次发布。使用 replay(ref, sequences) 读取序列。verify 仅比对已存在的完整成交和提示键格式，别名历史由 OMS 判定。
6. H7 在同锁依次调用 lookup、head、query、complete、head。query 每次追加一个屏障，同修订号回滚重读也必须追加。七流固定为 outcomes、orders、fills、corrections、positions、balances、unsettled，每流一页，空流同样提供终页。OMS 还须执行 verify_cut 和 verify_append，核原单、最早提示、前后缀与新屏障。源屏障不能证明本地已提交。
7. `evidence(ref)` 返回独立证据 1.0.0 的副本，保留原单、签发读取、映射、日志、原始事件和逐笔。原始字节按序号从 1 定位，MATCH 按 position 定位，以原单和 execution_id 关联。两单都有当前切面时 `account()` 同锁读出双币现金、余股限价占用、持股、订单、原成交、头和清单。`complete_account(cut)` 对照当前源。核清仍须独立核对本地已提交事实。源不写账、不释放预留。`counts()` 按引用区分入口、H3、网关调用、接受、成交、读数与屏障，限本实例生命周期，不能证明跨进程零增量。

### 合成复现

`tests/simulator_markets/join.json` 是六份 v49 合成撮合原像组成的数组，未填运行证据。输入与断言分离。见 `test_sim03_journal.py`。FULL 全成，LOST 原件按 2、1、2 回放，CANCEL 先港后美确认。运行原件可用专项命令追加 `-s -k test_two_markets`，查找 SIM03-EVIDENCE。运行时实例和尝试号按次产生。

使用指定节点的隔离 Compose，每轮空库。专项可用上述 run.sh data，完整回归须以相同隔离参数完整导出受测提交（包括 fixtures），离线安装 DATA 和 Core 锁定依赖。

```sh
python -m pytest tests/simulator_markets -vv -rs -p no:cacheprovider
python -m pytest -q -rs -p no:cacheprovider
```

回退先停写与消费，冻结未决，在退出进程前保全源原件、签发、尝试、消费、游标、预留和审计，再提交独立复核的回退 PR。
