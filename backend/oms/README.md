# OMS-01 · 独立合成恢复实验

每次实验只容纳 SIMULATOR/A 的一笔股票买入限价日单。每例使用独立空 PostgreSQL schema。数据库连接及锁内的会话、风险读者、时钟、模拟源由受信实验驱动器提供。禁止根据请求构造这些对象。仅使用本地合成输入，live_enabled=false、allow_options=false。没有网络入口或账户配置。

## 调用与恢复

1. 在全新实验库用 `store.initialize(db)` 建表。每个消费者使用独立空闲连接，固定同一 schema、UTC、默认元组行。严禁以新建 schema 恢复。启动时先调用 `Orders.recover()`，包括待办扫描为空时。任何异常都停止派发。无法取得同一库或原始记录时保持停写。
2. `intake(Request)` 在账户行锁下读 K 和 I。范围为环境和账户，R 等于 I。两键及原始内容都一致时返回 REPLAY，读取原状态，不重签。只命中一键或内容变化则 INTENT_CONFLICT，其他意图返回 ACCOUNT_BUSY。股票的 route、有效期、完整原始报价字节（含六处引用、时间、买卖方向、数量、价格、手数及条款）共同参与绑定。重新编码过的字节也视作不同。按 DATA-02 从独立路由检查报价。
3. `observe(stage, fence, presented)` 在 T1、T2、CALL、H3 当次读取可信 Observation。Approval 来自独立合成计划，包含决策、授权、预留 ID、原文摘要、币种、金额、窗口、风险版本和源世代。摘要只用于一致性。时钟、风控、存储、租约与源端接受须共用同一串行化边界。任何变化都须推进版本，实验仅由受信测试代码驱动。适配器不重入。
4. T1 一起保留原始依据、预留、唯一 outbox 及审计。PENDING 时用原 R 调用 `receive`，回执和 work 同事务提交后才 ACK。工作记录一直保留，只有状态 READY 可以领取。每次操作核对全部事实、审计链和独立的头记录。任一侧丢失或错绑都会持久标为 damaged，停止业务写入，保留其余事实和原预留。指纹防止误删误改，不防有权同时重写历史和锚点的写者。
5. `install_lease` 只接受递增世代。`dispatch` 必须出示当前 Lease。只有能证明尚未尝试的 READY 可在明确到期或撤权时原子关闭并释放。T2 在同一行锁内一次性消费并提交尝试。持久化后仅胜者可进入 CALL。源在接受锁内调用 H3 guard 并核对原尝试。调用栈消失便失去发送资格。数据库连接或提交回执丢失时，reconnect 必须指向同库同 schema，自动重读并返回 COMMIT_UNKNOWN/状态，调用方不得据此 ACK 或重发。
6. ATTEMPTED 中断和丢 ACK 均按 UNKNOWN 冻结处理。定时由实验驱动器调用 recover，仅按 R 查询原实例。源实例标识必须由可信源在启动时独立生成。查空、替换源、超时或残缺证明均禁止重发、换键或释放。持续缺证满 30000 ms 转 NEEDS_REVIEW，停止自动查询。此实验没有自动解冻、自动封存或跨进程恢复网关的能力。
7. `notify` 仅记录来源核实过的成交提示及收件时映射、水位、E/M 关联。别名冲突保留原件转人工。唯一写成交路径为 H7，避免回调和恢复并发扣减。每次重查取得新的屏障，逐位置重放原单、逐笔、终态和屏障。核对七流、已确认前缀和当前源端 complete。每流一页，空流也要终页。数据库回滚后源端可留同修订号的屏障，重查仍须新的位置。事务内按本域同源 execution_id 写唯一 fill、confirmation 和剩余预留。费用为零，成交按实际价，预留按余股乘限价。只有证明未成交余额的终态才写一次 release。确认本身不解冻。
8. Core 交接取 `oms_fact` 内 mapping、fill 和对应 confirmation。保留原 ticket、撮合位置、单笔股数、价格分、币种与原账前缀。fill 是交接事实，尚未记入 Core。这里未实现多订单、生产授权、自动调度、冲正、跨库原子提交或磁盘灾备。并行开发中的市场风控、网关、期权生命周期和账务须分别对接并独立联测。

## 故障边界与本地源接口

此处接口仅用于 OMS 合成实验。可信执行器建立时固定源对象及实例 ID，T1 固定风险许可的日志世代。尚未尝试的 READY 可由持有效租约的新执行器领取。T2 同提交固定实际发送实例，之后每次访问必须先核原实例和世代。跨进程无法找回原源时，替换实例上的查询次数应为零。恢复 ATTEMPTED 和先换租均从尝试的 claimed_at 起算 30000 ms，普通查询不刷新起点。

先锁账户再锁本地源，持有到数据库事务结束。源写者使用同一可重入锁。T2、CALL、H3 分别从 terminal 读取终局索引、独立日志位置、订单和映射。四者均须明确为空，且本地无映射。缺项、孤立位置或超时一律阻断，明确到期或撤权也不能跳过。模拟源的 terminal_reads 与恢复 lookup 计数分开。

恢复时在同一源锁内从 head 读取位置及完整前缀摘要，再查询并核对返回包与当前源。在本实验每次查询只追加一条屏障，前后源头必须恰增一，返回的前缀与末位分别匹配两次读取。回滚后本地可复用修订号，缓存旧屏障不可复用。

收件时一并保存 REPORT 的审计序号和当时已确认的 W。按整数收件序号还原每个 X 的首次关联，重投不能更新它。扫描提交日志时，若撮合前最近的屏障已越过首次 W 且修订号达到首次关联版本，则拒绝整次交接。缺失版本的旧记录保持冻结，不从重投推算历史。

## 无单回调隔离（ADR 0002）

独占空账实验使用 `quarantine.receive(db, read_report=...)`。由受信本地驱动在账户锁内一次交付同件的 `(Session, bytes)`，会话独立于报文。逐投核 SIMULATOR/A、LOCAL_SIM/sim1、REPORT 权限及双关。读口不得重入或自行确认收件。缺少可信来源时停步，不在 A 下占键。已绑定订单沿用 `Orders.notify`，隔离入口拒绝接管。读取或提交异常时保全原件，仅按原库历史查证，不自动重投。

指派按环境、账户、来源和原事件号去重。首次写入 `assignment` 和本地 `alarm`，相同规范内容只追加投递记录。同号异文另留一次冲突告警，原映射不变。标识不稳定时冻结待查。无单股票 FILL 单独隔离。每次隔离在同一 REPORT 事务内按审计序号保存 `quarantine` 原件与摘要，冻结 HOLD，无任何交易键、授权、资金或持仓写入。告警仅在本库可见。

S23 从初态到第三投后逐次新连复核。原开账和空股票账批只支持股票复算，四次期权张数均为 UNKNOWN，双列验收 BLOCKED。PA 自述不作持仓证明。停用时先保全隔离记录和审计链，撤调用后撤入口，无迁移，禁止清库或自动解冻。

## 静态期权历史

`history.py` 仅依赖标准库。每条路线独立 SQLite 文件。使用 create 一次建库，重开时 restore 验整段前缀，replay 在事务内只追加下一条固定样本。比对原字节和两份固定源摘要，已处理的相同事件只读返回 DUPLICATE。乱序和错绑保存在独立隔离表。样例三张，给定部分指派一张、余二张待撤、撤销一张、最后一张到期。事件只描述给定历史。无交易任务、执行器、持仓、资金或预留接口。禁止用历史推断真实指派、执行或交割。

## 固定向量及复测

市场输入取 `contracts/market-v2/examples.json`，股票买卖价取 `tests/data/market_quotes.json`，独立预期取 `fixtures/synthetic/oms/{stocks,history}.json`。下表金额为原币分，日期为 2026 年合成 UTC。

|向量|日历|场景与预期|
|---|---|---|
|US-S · D2-US-S-dst|us-eq-2|03-09 13:30，10 股，预留 USD 10000，撤单途中成交 4 股后释放 6000|
|HK-S · D2-HK-S-reopen|hk-eq-2|03-09 05:00，2 手 200 股，预留 HKD 400000，成交 100 股后释放 200000|
|US-P|us-opt-2|03-09 13:35 起，03-20 20:00 到期，错别名隔离，重复指派不追加|
|HK-P|hk-opt-2|03-09 05:05 起，03-20 08:00 到期，缺页停读，重启保留原件|

按 [Ops 隔离环境](../../docs/operations/simulator/README.md) 在指定节点使用完整提交导出，需包含 fixtures，默认 run.sh 的筛选清单未包含该目录。用同版 Compose 和 runner data、只读挂载、断网、每轮独立空库、已校验的离线锁和 wheel。全套另需 Core 的锁定依赖。第二条必须另启空库，与 DATA-01 全套各自执行原始迁移。它只验证原版 SYNTH/USD 接口，单独计数，不将任何 v2 输入送入 v1。

```sh
python -m pytest tests/oms -vv -rs -p no:cacheprovider
python -m pytest tests/oms/v1_contract.py -vv -rs -p no:cacheprovider
python -m pytest -q -rs -p no:cacheprovider
```

回退先停全部新写入和消费者，冻结未决单。导出账户控制、原事实、审计、源日志及独立历史库，保留已消费授权、预留与成交键。经独立复核另提回退 PR。不得删除历史重建可派发状态。

## OMS-02 · 同一模拟账户的双市场交接

沿用 [ADR 0004](../../docs/adr/0004-simulator-handoff.md) 和上文的连接、开关、时钟与恢复限制。接口示例见 `tests/oms/test_handoff.py::test_pair`。每个 FULL、LOST、CANCEL 实验使用独立空库或空 schema，组内两地共用一个账户行、审计链、签发实例与 LOCAL_SIM。原版单单实验保持独立。

1. 受信驱动器在启动时固定两条完整的 RISK-03 Submission、各自时钟和实验故障。执行 `handoff.Account(generation, submissions, clock, fault=...)`，再用 `initialize(db)` 建一次库。clock 按原 ref 读取 UTC 毫秒。每个消费者用 `open(db, route, read, reconnect)`，read 按 stage、route 独立核会话与当前风控输入。恢复时复用原 Account、原 schema 和原日志。禁止拿新实例替补。上游仅支持单进程，若源进程丢失，原订单只能冻结待核。
2. 用原 request 执行 intake、receive 和 install_lease，再 dispatch。T1 首次签发、原请求、唯一预留、outbox 与审计同提交。重投只读原件并记审计。两地均在首笔 H7 扣减前完成签发和提交，Shield 的签发簿仅支持全额预留阶段。额度只计一次。T2、CALL、H3 分别从同库重读，源锁内保留至提交。READY 过时请求由 Shield 核定，无许可。胜者栈丢失只走 recover。
3. 重启先执行 recover。未映射的未知提交按原 claimed_at 和已有冻结的较早者计算截止，满 30000 ms 前仍可找回，达到即停查。CALL 事务回滚可能没有本地 call、guard，确认时保留独立源 H3 凭据，禁止倒填本地成功记录。H7 复核同一 ticket、六个 MARKER、位置 7、最早提示、七流、前后 head 和源原文。成交在账户级 oms_fact 中使用 (fill, execution_id) 唯一键。撤中成交先扣减成交部分，双方终态均核对后，按港、美顺序调用 `Account.release(db, route)`，每笔只写一次剩余预留释放。拒绝、回滚或缺证时保留未决。
4. Core 可从独立空闲连接读 `handoff.evidence(db)`。返回脱离数据库的副本，含 scope、source、revision、audit、orders。每个 route 下的 state 与 facts 对应同一已提交版本。单值以 one 为键。submission、origin、issuance 记录原请求、签发与四摘要，outbox、receipt、work、consumption、attempt、risk、call、guard 为实际阶段记录。mapping、fill、confirmation 与 source 分别提供原接受、成交、按水位索引的 H7 及源凭据。source.events 按 UTF-8 编码可还原原字节。Core 应另读原实例的 evidence、account、complete_account 及 issuer.issuances，独立验证后再决定入账。该接口不触发查源、授权或入账。

### 同版离线恢复

`offline.create(path, context)` 在独立 SQLite 文件保存 Vega 四份原历史、持仓原件和索引。逐页调用 `append(path, route, context, raw)`，页与游标同提交。用 `restore(path, route, context)` 重验全部已提交前缀，返回原始页字节元组。重复输入只读，冲突、错版和缺页写隔离表，损坏的已提交前缀停读。不得与上一版静态 PUT 日志拼接。仅记录历史，无执行器。局部股票计数对照不能替代 QA 全程零增量观测。

复测沿用上文完整导出及独立空库命令。新增专项可执行 `python -m pytest tests/oms/test_handoff.py tests/oms/test_index.py -vv -s -rs -p no:cacheprovider`。异常回退先停新写和消费，冻结未决，保全原源、签发簿、控制行、事实、预留、审计和离线日志，另提独立复核的回退 PR。禁止以旧版恢复双市场库。
