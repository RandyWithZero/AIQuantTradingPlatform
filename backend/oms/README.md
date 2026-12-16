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
