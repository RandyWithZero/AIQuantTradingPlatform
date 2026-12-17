# RISK-02 美港市场本地风控

仅用于 ADR 0003 固定合成日、SIMULATOR/A、live_enabled=false、allow_options=false。与 v1 共享不可变值类型，不改动旧事件或调用 v1 下单接口。股票只计算本地模拟决定和内存额度。没有授权签发、可领取任务、网关、成交或账本写入接口。

## 接入约定

一个模拟账户实验共用一个 `gate.MarketGate(read)`。由可信测试计划选择 route，调用 `preview`、`enter` 或 `before_call`。每次在同一实例锁内调用 `read(stage, route)`，一次性重读 `checks.Evidence`。读者不得回调本实例。上游负责一致性、完整性和鉴权。禁止用请求、旧决定或日志补齐证据。

- `Request.raw` 是带查询参数的 DATA-02 信封原字节。`quote_hash` 必须指向独立保存的原始报价字节 SHA-256。DATA-02 分别校验请求与可信 history 的唯一可见最新报价。仅 side、price_minor、qty、lots 可作为独立查询变化，原时点、静态绑定及信封必须一致。只读修订报价不可用于新增风险。
- `request_hash` 按顺序对 key、intent_id、strategy_run_id、strategy_version、expires_at、quote_hash、SHA-256(raw) 的紧凑 JSON 数组取 SHA-256。每次返回并追加 Audit，包含首码、请求摘要、已核实行情摘要、匹配的原请求摘要与本次预留分值。六处静态引用、摘要和 Audit 均不赋予交易权。
- PREVIEW 和 ENTRY 要求 RISK 会话，CALL 要求 EXECUTOR 会话。股票限 BUY LIMIT DAY、无费用、同币种全额现金。授权精确匹配策略运行、版本、市场、合约、币种、档位、策略开关、独立政策摘要与账户风险版本。行情与持仓年龄均须在 [0, 5000) 毫秒，时钟误差为零，到期等号拒绝。可信方须在撤权、断线、停机等失效后推进全账户风险版本。实例观察到这些状态时也会阻止旧版本恢复。
- 账户失效与请求首码分开处理。六条路由的三个入口都在同锁鉴权后记录风险版本。当前版本发生撤权、冻结、停机、健康异常、策略关闭或决策时刻缺失及格式损坏时，该版失效。时刻无法解析仍首报 CLOCK_UNTRUSTED，完整期权仍报 OPTIONS_DISABLED。缺版本的停机或撤权使最后已知版本失效，重复观察不累加。旧版本不能覆盖新版本。未鉴权、跨域会话不能推进版本。恢复后只有更高有效版本和新双键才可重新申请，原预留及审计保留。
- 组合是完整的单市场现金分区，USD 与 HKD 独立，不换汇。cash_cents 为预留前现金，recent_orders、outstanding 和 reserved_cents 只含本实例以外的同分区订单。按意图和预留双键核对未成交买单，完全相同的重复投影只计一次，冲突或 UNKNOWN 阻断。单笔按限价预留，持仓按卖一、未成交按限价与卖一较高者算敞口，集中度分母为现金加持仓买一估值。融资、跨币种敞口、衍生品和指派压力不在可表示范围，存在这些风险时必须标记组合不完整并阻断。
- 只有新股票 ENTRY 能产生 SIM_RESERVED。重投原键原意图重验后返回 REPLAY，同键异载荷或单键冲突报 INTENT_CONFLICT。CALL 要求原单、当前授权与原预留一致，替换本单重算额度。仅一次返回 SIM_RECHECKED，后续不重复。拒绝保留原预留。独立的 `checks.recovery_access` 只校验 RECOVERY 的 CANCEL 和 RECONCILE 权限，实际处理仍需核对原单。
- US-C、US-P、HK-C、HK-P 在任何入口均先核行情，完整输入经 OPT-02 仍为 OPTIONS_DISABLED。禁用预览不能成为股票授权。生命周期样本不属于查询格式。

## 复测与回退

在指定节点的断网只读容器内使用完整提交导出、DATA-01 与 Core 离线依赖。执行 `python -m pytest tests/risk_markets -vv -rs -p no:cacheprovider`，另用 `-q -s` 查看逐例输出，再执行 `python -m pytest -q -rs -p no:cacheprovider`。固定样本取自 `contracts/market-v2/{examples,vectors,rules}.json` 和 `tests/data/market_quotes.json`。可信合成输入见 `tests/risk_markets/conftest.py`。

只验证单进程、单实例。无持久化、跨进程原子性、重启恢复、预留释放或真实执行能力。不得用新建实例绕过未决记录。回退先停止新增风险，冻结未决，保留原始请求、行情、授权证据、预留和审计，另提独立复核的回退 PR。
