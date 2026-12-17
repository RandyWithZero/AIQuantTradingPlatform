# QA-02 · 四行合成验收

仅适用 ADR 0003、market-v2 2.0.0、策略 run/v2、raw-v1 的固定合成日。SIMULATOR/A，两个开关均为 false。经济量以原币分和股记录。四行均 **BLOCKED**，详见 [美股](us-stock.md)、[港股](hk-stock.md)、[美国期权](us-option.md)、[香港期权](hk-option.md)。本组测试检查已具备的能力及缺证时的拒绝行为。送审和合入后均须单独记录逐例结果。

## 复测入口

按 [隔离运行说明](../../../operations/simulator/README.md) 导出完整的受审提交，包含 fixtures 和合成测试，使用同提交 Compose、只读断网 runner data、锁定依赖和新建的临时 PostgreSQL。全套另需 Core 的离线包。以下是容器内命令，各用独立空库。环境不符时出现的 skip 一律记 NOT RUN。

```sh
python -m pytest tests/acceptance/simulator -vv -s -rs -p no:cacheprovider --tb=short --junitxml=/tmp/result.xml
python -m pytest -q -rs -p no:cacheprovider --tb=short --junitxml=/tmp/result.xml
```

输入根目录为 `tests/acceptance/simulator/markets/`。从 `contracts/market-v2/examples.json` 和 `tests/data/market_quotes.json` 的 books 构造六份 Q 行情。按 `quotes.tsv` 的 base 套用 JSON 合并补丁，逐份核对原字节摘要，再向 route 指定的行情和风险入口提交。时段、错绑和金额的期望均在调用前固定。通过 `QA02` 后的用例标识查找日志。

## 股票证据边界

- `test_raw_gateway_boundary` 在合成计划内执行。风控 ENTRY 三投，OMS 分别创建、重放、重放，双消费者竞争。OMS 的原始 Approval 来自单独的测试计划，MarketGate 仅返回 Audit 及内存预留。测试驱动器核 T2 已提交的尝试、消费、原单、租约及 CALL，执行 H3 检查，再用模拟 Grant 驱动网关一次。此处没有跨模块原子签发保证。拒单另测 SIM_REJECT。
- `join.tsv` 和 `join/` 在撮合前固定六个不同的成交号。查日志中原始事件十六进制、摘要、ticket、状态和审计。丢 ACK 后仅在原实例重连和读取，核对 2、1、2 回放。原始响应无法满足 `backend/oms/proof.py` 的 Acceptance 及七流新屏障，单测要求冻结 UNKNOWN、全额保留，无 mapping、confirmation、fill 或 release。直接将原 ACK 作为 Core 接受凭据的负例须冻结 ACCEPTANCE_MISMATCH。
- `test_independent_oms_source` 单独使用 OMS 实验源验证七流、缺页、早报、断点和错源。`test_cash.py` 单独使用 Core 预先接受的两单，在同账核原件重投、换别名、重复成交、差一分、撤销切面和写进程退出。两者均不可替代实际交接。两份 X1 原件缺证应报 MISSING_ACCEPTANCE。另用两份独立受信计划投影，双向均须先记一次、重复两次，再冻结 EXECUTION_CONFLICT。
- 复验需要受信适配器从独立记录证明决定与授权、消耗与租约、网关接受与 OMS 屏障、Core 原单与尝试的一一对应。禁止将运行号替换为固定 O-/T-，禁止用回调补造凭据。原始负例仍须拒绝。正常路径须另测一次有效接受、一次交接、一次入账及原预留核销。

## 期权证据边界

`test_offline.py` 分开核 `fixtures/synthetic/option-lifecycle/` 全历史、`fixtures/synthetic/oms/history.json` PUT 静态日志和 `tests/core_markets/trials.json` 试算。变体和事件先核对应的 inputs.tsv 摘要。逐行见 `vega.tsv`、`oms.tsv`、`core.tsv`。调用观察限当前线程选定的股票接口，另读隔离 OMS 表、Core 余额及拒收审计。MIMIC 必须进入股票审核一次并冻结，不能产生分录。独立空库未变仅作对照。还缺同版事件映射与覆盖授权、预留、待办、消费、网关、写账及实际持仓的全程计数，不能以未接入填零。

若发现版本漂移、重投重复入账或缺证放行，停止新增和消费，保留原始事件、审计、未决预留及尝试。测试增量可经独立评审另提回退 PR，无共享迁移。Paper、实盘、生产与真实行权均未运行。
