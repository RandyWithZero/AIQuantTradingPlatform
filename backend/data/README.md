# DATA-01 模拟存储接口

适用 ADR 0001 草案 0.9、事件 1.0.0 和 PostgreSQL 16。仅供隔离实验使用，每例独立空库。限定 SIMULATOR/A，live_enabled=false，allow_options=false。所有键均带环境和账户，其他域直接拒绝。调用方提供可信会话范围、UTC 时钟、已拒绝重复 JSON 键的事件及独立签发记录。此模块不加载账户、连接配置或外部行情。

## Core 和 Relay 的事务边界

使用 psycopg 3 默认元组行、READ COMMITTED、UTC 时区。写操作由调用方持有同一连接、同一账户锁和显式事务。异常必须退出事务并回滚。死锁、序列化失败或提交结果不明时，按原键重新读取。禁止以自增值、时间或最后一次读取位置跳过未确认项。

1. T1 锁内完成权限、时效、来源、持仓、预留和风险复核。调用 `backend.data.outbox.record(conn, scope, intent, decision, issuance, now)`，返回 `(created, original_decision)`。scope 是可信元组，now 是 UTC 毫秒 Z 字符串。意图和决定使用完整信封。拒绝时 issuance 必须为 None。放行时它来自可信风控，包含 environment、account_id、decision_event_id、decision_hash（完整决定的规范摘要）、authorization_id、reservation_id、valid_from、expires_at、risk_version（正整数）。样例构造仅用于测试。调用方负责验证签发者、信号因果、当前风险版本和撤销状态。摘要只用于核对内容。
2. 仅 created 为真且原决定放行时在同事务写入实际预留。首次业务审计与业务写入同提交，每次请求均须审计。审计失败回滚。K 和 I 必须同时匹配原规范内容。重放只返回原决定，不刷新授权。拒绝无通知。data01.outbox 是不可变放行行的投影，R 固定等于 I。不能从它推断当前可派发状态。
3. H2 后在新快照用 `pending(conn, scope)` 重扫已提交、无回执的意图 UUID，禁止用 T1 自身的写入提前发布。允许重复发布。接收事务调用 `receive(conn, scope, intent_id)`。首次返回原意图、决定和签发记录，必须把 Relay 的持久待办与回执同事务提交。重复返回 None。事务提交后才确认消息。崩溃前未提交则重读，已提交从 Relay 持久待办恢复。禁止在此事务中调用网关。
4. 本接口只负责本地通知。授权消费、到期清理、租约栅栏、T2 尝试、UNKNOWN 对账及 T4 成交别名和账本分别由相应模块负责。回执不能证明已提交订单或已成交。ATTEMPTED 恢复时必须冻结核对，禁止重发。

若预查未命中后插入产生 `psycopg.errors.UniqueViolation`，必须让异常穿过最外层 T1，禁止只回滚保存点并提交先前写入。回滚后新开事务，重取同一账户锁，调用 `replay(conn, scope, intent)` 核对 K、I 和原载荷。相同则读取原决定并审计本次请求。不同或无对应原单时回滚，在独立拒绝审计中保留冲突，禁止重新签发。其他表的唯一冲突不能按意图重放处理。

`data01.inbox` 通过持久接收行和原始签发外键还原收件历史。按环境、账户、意图及授权 ID 与下游待办核对。回执缺待办、待办缺回执或绑定不符时冻结核查并保留预留，不能据收件历史生成新尝试。实际账户锁、审计与待办仍由调用方实现。测试中的 `probe` 表只验证跨连接事务边界。

## S19 同一查看者的两次拒读

仅供独占、短时、全新的合成库。原内部调用不传新参数时保持不变，不能当作查看者审计。S19 在 001 和本例 schema 就绪后，用空闲写连接调用一次 `backend.data.order_reads.initialize(db)`，在本例 schema 创建独立追加表，不改 001、原账户控制行或业务历史。仅该接线需要 Core 的 Session 与依赖。

Relay 在 `_orders` 保留原账户锁、逐次实参观察与拒绝断言。把外层 `with db.transaction():` 换为 `with order_reads.denials(db, viewer, original) as pair:`。传原 A 查看者对象和规范 I 字节。用 `pair.origin` 对照原 `(session.datid, session.pid, session.backend_start, xid)`，两次方法调用均加 `viewer=viewer, audit=pair`。只允许依次拒绝 B 的 pending、replay。每次在事务内只捕获原生 `ValueError("FORBIDDEN")`，核空异常字段、无上下文和原因，保存当次 `pair.request_ids[-1]`。其余错误穿出整笔。两项原号来自各自拒绝时的 INSERT RETURNING，不放入异常。不得按后查结果补号。

在捕获 replay 拒绝时另存 `pair.parent_id`。此前该值为 `None`。两次拒读均已写入后，数据库在同一事务内为 `read_orders_B` 生成父 UUID，`qa03_order_read_parent` 通过同域、同事务、同查看者的两个外键分别引用 pending 和 replay 原号。提交前按原行核对三件及其物理事务，缺件或异常整笔回滚。旧实验库不补建或回填。

退出后用同库同 schema 独立连接调用 `pair.verify(reader)`，与两次留存的子号按序比对，另核 `pair.parent_id` 与留存父号一致。此调用联查三行、提交状态、xid8、xmin 低位、会话、查看者关联号、原 I 摘要及操作，返回值仍为两子号。随后余额查询沿用同一 viewer。`viewer_ref` 只关联本次已解析的同一 Session 实例，不能证明跨进程身份或代替鉴权。拒绝不查 B 数据，未授权新读能力。缺证或提交结果不明即停，保留原件，禁止补写或重试。

待获准的断网隔离和独立监护齐备，使用合并依赖、独立新库执行 `python -m pytest tests/data/qa03_order_reads.py -vv -rs -p no:cacheprovider`。撤回先停接线，保留审计和原库，另提回退提交。带历史的库不得执行 001 down。

## 合成行情

`backend.data.quotes.store(conn, scope, quote)` 只追加原始观察。as_of 为源端报价时刻，received_at 为首次收到时刻，available_at 为最早允许读取时刻。三者为非递减 UTC 毫秒。历史查询 `lookup(conn, scope, instrument, at)` 和单域样本回放 `visible(scope, instrument, at, snapshots)` 先排除任一时间晚于 at 的样本，再按源时间和可用时间选最新版本。相同优先级有歧义则隔离。可用时间不可回填到首次可见之前。

价格用整数分。SYNTH 使用合成美元，HK_SYNTH 使用合成港元且仅供时段测试。US-fixture-v1、HK-fixture-v1 只覆盖代码列出的样例日，分别使用纽约和香港本地时间。raw-v1 和 split-2-for-1-v1 是独立样本版本，拆股发布前保留原价。许可限定 SYNTHETIC_ONLY。原始异常样本不能进入决策输出。查询抛出 ValueError 携带原因码，调用方记录隔离审计并停止使用，不退回旧价。报价年龄按源时间计算，5000 ms 起过期。这里的本地原因码不扩展 RiskDecision 枚举。

## 复测与回滚

仅限指定隔离容器。离线安装清单针对 Linux x86_64 和 Python 3.12，使用已核验的 wheel 目录。从仓库根运行。

```sh
python -m pip install --no-index --find-links /wheels --require-hashes -r tests/data/requirements.txt
python -m pytest tests/data -q -rs
```

无 Ops 环境时数据库例明确跳过，迁移解析仅检查语法。Ops 测试约定为断网隔离容器内的专用 Unix socket /run/data01，端口 5432，临时库和角色均为 data01_test。角色仅需在该库创建 schema 和临时表。每次使用全新空库，禁止挂载宿主数据库。先在空库验证以下往返，再在空库启用数据库用例。用例自行执行 up、down、up，并保留非空历史直至隔离实例销毁。

```sh
psql -X -h /run/data01 -p 5432 -U data01_test -d data01_test -v ON_ERROR_STOP=1 -f db/migrations/001_simulator.up.sql
psql -X -h /run/data01 -p 5432 -U data01_test -d data01_test -v ON_ERROR_STOP=1 -f db/migrations/001_simulator.down.sql
DATA01_OPS_TEST=1 python -m pytest tests/data -q -rs
```

迁移使用事务，已有同名 schema 会失败。停止写入后，仅空库可执行 down。非空时冻结、保留原库和去重记录，在隔离副本上验证兼容读者。代码回退另提 revert PR。禁止删除历史后重新派发。

## DATA-02 · 分市场合成报价

只读入口 `backend.data.market_quotes` 遵循 [ADR 0003](../../docs/adr/0003-market-snapshots.md) 的固定合成计划。仅用于 SIMULATOR/A，两个交易开关均关闭。旧 `quotes`、数据库、事件及订单路径不变。没有 v2 写入、交易授权或提交能力。

- `screen(route, at, raw)` 检查一条 UTF-8 JSON 字节串。`route` 和决策时刻 `at` 由可信测试计划独立提供。外层字段为 `snapshot_id`、`snapshot`、`received_at`、`available_at`、`license`、`adjustment_version`、`delayed`、`bid_minor`、`ask_minor`。内层 `snapshot` 是完整 market-v2 快照。规则取自固定摘要的 `contracts/market-v2/rules.json`，版本 2.0.0。六处引用均须匹配预期合约及 trace。不得根据报价反推路由。
- `snapshot.as_of` 是源端产生时刻，接收和最早可读时刻依次不早于前者，均为 UTC 毫秒 Z。决策时须全部已可见。源端和决策时刻须在同一当地日期、同一开市窗口内，含开不含收。禁止跨午休、跨日和未知日回退。
- 通过可见性、账户域、路由、绑定和报价校验后，期权按决策时刻判断上界。`at >= expires_at` 优先报 `EXPIRED`，即使源时刻已经越过交易截止。`last_trade_at <= at < expires_at` 报 `TRADING_ENDED`。源时刻不晚于决策时刻，故通过上述检查时两者均未到截止。再分别核对源端与决策时刻的生效日和交易窗口，最后按源时间判断 5000 ms 起过期。
- 报价仅限 `SYNTHETIC_ONLY`、`delayed=false`。默认 `raw-v1`，股票另可读取独立的 `split-2-for-1-v1` 合成修订。读取器不计算复权。调整期权使用独立 PUT 条款，不套用股票拆股。双边均为 1 到 999999999 的整数分，按各自档位检查，买价不得高于卖价。快照的 `price_minor` 为独立查询价，按同一档位检查，不用作买卖价。数量等于手数乘每手单位并符合步长。
- `visible(route, at, history)` 读取可解析的有限字节串序列，先按合约和三时刻筛选。仅对可见数据按该合约内的快照 ID 去重，同 ID 不同字节报 `SNAPSHOT_CONFLICT`。按源时间、可用时间降序选择，首位并列报 `SNAPSHOT_AMBIGUOUS`。最高优先级记录不合格就隔离，禁止挑旧价。无法解析的信封、重复键或不可确定的时钟会中止读取。
- 成功返回不可变 `MarketQuote`，包含原始字节、三时刻、币种、单位、日历版本及双边价。`contract_status` 股票为 `CONTRACT_VALID`，期权始终为 `OPTIONS_DISABLED`。失败抛出带本地原因码的 `ValueError`，调用方保留原文并隔离。引用只证明静态绑定，后续使用需另核完整原始证据和权限。

### 样例与复测

[机读样例](../../tests/data/market_quotes.json) 的 books 按合约键提供买卖价。按 route 从 [examples.json](../../contracts/market-v2/examples.json) 取独立副本，替换 as_of，收取与可用时间初始均等于源时刻。sessions 列出决策时刻、预期首码和 ID。另按 [vectors.json](../../contracts/market-v2/vectors.json) 重放上游向量。构造及异常覆盖见 [测试](../../tests/data/test_market_quotes.py)。

|类别与合约|日历版本与单位|可用 / 隔离样例 ID|
|---|---|---|
|US-STOCK · US-S|us-eq-2，USD 每股 1 分档，1 股一手|D2-US-S-winter、D2-US-S-dst / D2-US-S-stale|
|HK-STOCK · HK-S|hk-eq-2，HKD 每股 5 分档，100 股一手|D2-HK-S-reopen / D2-HK-S-lunch|
|US-OPTION · US-C、US-P|us-opt-2，USD 每权利金单位 5 分档，1 张一手|D2-US-P-adjusted / D2-US-C-cutoff|
|HK-OPTION · HK-C、HK-P|hk-opt-2，HKD 每权利金单位 2 分档，1 张一手|D2-HK-C-reopen / D2-HK-P-cutoff|

日历只覆盖 2026 年 3 月 6、9、20 日普通市，10 日半日市，11 日全休，股票另含 1 月 5 日。纽约只抽样春季偏移变化。3 月 20 日期权单独截止，纽约 15:45、香港 15:30，均于当地 16:00 到期。上述日期与条款只供合成测试，不能推断真实交易所规则。

按[离线环境说明](../../docs/operations/simulator/README.md) 准备指定节点和锁定依赖，设置 EXPECTED_HOST、WHEELS、SOURCE_REV。标准入口导出 tests 下的 JSON 和 contracts，逐项日志中 DATA02 后依次为样例、路由、预期日历及版本、源端、接收、可用、决策、预期与实测码。

```sh
ops/simulator/run.sh data python -m pytest tests/data -vv -rs -p no:cacheprovider
ops/simulator/run.sh data python -m pytest tests/data/test_market_quotes.py -q -s -p no:cacheprovider
```

回退时先停用新增读取方，保留源记录、修订及隔离证据，经独立复核另提回退 PR。无需回滚数据库。
