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
