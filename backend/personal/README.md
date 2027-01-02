# 个人版合成演示

本地单用户，默认中文，可切换英文。仅 SIMULATOR/A，live_enabled 和 allow_options 均固定为 false。界面与服务在同一网络命名空间。无外部模型、券商、Paper、实盘或生产连接。构建、运行及验收均 **NOT RUN**。

## 获准后启动

各项须有本版批准、独立监护就绪回执、指定断网隔离容器与已核离线依赖。服务使用 Python 3.11+、时区数据、SQLite 和[既有 Python 依赖](../../tests/data/requirements.txt)。既有模块导入 psycopg，演示无需 PostgreSQL 服务。单测按下文获准的节点独立执行，无需先构建或启动页面。纯 API 专项见[同服务急停与重启约定](#同服务急停与重启约定)。

完整页面按 [Ops 离线说明](../../ops/personal/README.md) 使用 [offline.sh](../../ops/personal/offline.sh)。以下命令从只读的 `/src` 执行。

1. 构建副本预置只读 [Web 依赖](../../apps/web/package-lock.json)，单独挂载可写 `/out`，不挂数据目录。执行 `sh ops/personal/offline.sh build` 新建 `/out/dist`，目录已存在即停。
2. 构建成功后，外层核对同版 `index.html`、`app.js`、`app.css` 三件齐全，将整个 `/out/dist` 只读挂载到运行副本预留的 `/src/apps/web/personal/dist`。缺件或混版不得启动。
3. 每市每案独占持久可写的 `/work`。新案须确认 `/work` 为空，再执行 `sh ops/personal/offline.sh start-new`（`--db-mode new`）。
4. 仅在同案重开时，由外层确认原进程退出、验明 `/work/demo.sqlite3` 是本案原库后，才可执行 `sh ops/personal/offline.sh start-existing`（`--db-mode existing`）。外层须持续独占数据目录。

两种模式均由 SQLite 以 `mode=rw` 打开已加锁的路径。旧调用省略 `--db-mode` 会按路径是否存在推断模式，缺库时可能新建。新建遇已有文件、重开遇缺库或空库、对账失败均须停步。禁止预建空文件、补表、换库或省略模式重试。

等服务打印 `SIMULATOR/A  http://127.0.0.1:8765/` 后，在同一网络命名空间打开该地址。只映射三个静态资源、GET /api/state、[GET /api/strategy-replay](strategy_replay.md)、[GET 和 POST /api/broker-binding](#券商账户模拟绑定)、GET /api/broker-reports、GET /api/option-replay、[GET /api/option-trial/{route}](#期权买方单腿只读试算)、POST /api/control 和 POST /api/backtest。先在暂停状态应用配置，再点自动运行。每两秒走一帧，页面轮询不触发订单。首次默认配置如下。

```json
{"strategy":"demo","model":"offline","route":"US-S","qty":10,"max_shares":200,"max_order_minor":500000,"stop_loss_bps":500,"min_move_bps":0}
```

- 美股和港股用独立新文件。港股选 HK-S、200 股，100 股一手。每个文件首帧后锁定市场，持仓后不能放宽止损。仅首帧可买，后续行情持续估值。阈值 102 基点时首帧为 HOLD。异常信号停在 REVIEW，不出单。
- 暂停保留游标。急停经服务端确认后锁定。止损按剩余股数的原买价与现价比较，达到阈值即持久停机，保留当帧估值。只有暂停时主动请求[显式退出](EXIT.md)才会模拟卖出。关闭页面不会自动停机，先暂停或急停并核实返回。
- 持仓恢复运行前按最后已核且未失效的估值复核止损线。命中时 start 的响应直接为 STOPPED，先于下一帧或回放结束。快照顶层 `stop_reason` 取 `STOP_LOSS`（止损）或 `STOP`（手动急停），无停机原因时为 `null`。停机后仍持仓，估值停止，阈值不保证损失上限。
- 重启复用原路径。先核原单、回调、七流快照和账本，运行中的会话恢复为暂停。已确认且未入账的完整原件仅续记一笔。只见预留或发送尝试时保留资金并转 REVIEW。库损坏拒绝启动。禁止换库绕过未决或自动重发。
- 两地期权均禁用，不以预览代替成交验收。统一执行接口只装配本地模拟器，IBKR、老虎均未实现连接。

## 保存与恢复内置模型

暂停时用 `configure` 显式选择一个本地模型。两市 101 基点下，默认 `offline` 首帧给出 BUY，仍须通过独立风控。`hold_only` 始终观望。仅旧库配置缺少模型键时按 `offline` 读取，缺少阈值按 0 解释。显式空值、数组或未知标识会被拒绝。失败不切换模型。

保存后，当前策略回放从空仓首帧起算。模拟账户从原游标继续，保留历史首帧的模型、信号和原单。换成只观望仍检查原持仓止损，改回阈值模型也不补买。重开先按原配置对账，不重算历史。旧库缺首帧证据时继续显示未知。

另获本版许可后从仓库根分项复核，第二条需要回环。回退先停模拟，保全原库和未决记录。已使用 `hold_only` 的库不得交旧版续写或改写成 `offline`。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_model_choice.py
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_strategy_replay_http.py
```

## 券商账户模拟绑定

按 [ADR 0007](../../docs/adr/0007-personal-broker-binding.md) 调用同源回环 `/api/broker-binding`。不带查询串，使用 `credentials: "omit"`，不输入真实资料或凭证。GET 无请求体，返回当前状态。POST 要求同源 Origin、application/json、1 至 4096 字节 UTF-8、键唯一且值为字符串。成功返回 200 和当前状态。以下占位符必须取自当次服务端返回，不能写死或落日志。

新页每次 GET 和 POST 都用 `crypto.getRandomValues` 生成独立的 16 字节随机数，转成 32 位小写十六进制发送单个 `X-Binding-Request`。非法或重复头在消费和写入前返回 400。按 ADR 0007「本次响应凭据」用实际发送的请求字节和 `arrayBuffer()` 的原始响应校验 200 的 `X-Binding-Proof`，再核下表。缺证或错配清旧转未知，手动核实，禁止自动重发。旧调用缺头时无凭据，新页禁止降级。

| POST 样例 | 响应与操作 |
|---|---|
| `{"action":"authorize","source":"IBKR"}` | 从 `sources` 选 IBKR 或 TIGER。CHOOSING 展示 `choices[].label` |
| `{"action":"select","source":"IBKR","flow_id":"<当前>","option_id":"IBKR-DEMO-2"}` | 从本次 choices 取 option_id。CONFIRMING 返回新 flow_id、选项和脱敏 label |
| `{"action":"confirm","source":"IBKR","flow_id":"<更新后>","option_id":"IBKR-DEMO-2"}` | 仅 SIMULATED 且 saved 为 true 才显示已保存模拟选择，保留当前 binding_id 供解除 |
| `{"action":"cancel","source":"IBKR","flow_id":"<当前>"}` | 取消待定流程，返回 UNBOUND |
| `{"action":"unlink","source":"IBKR","binding_id":"<当前>"}` | 解除并核实记录已删除，返回 UNBOUND、saved 为 false |

成功视图中 `synthetic=true`，`connected`、`trading_enabled`、`live_enabled`、`allow_options` 均为 false。任何状态都不连接券商，不切换回报来源或 LOCAL_SIM。待定流程自授权起 120 秒有效。换户先解除。重启丢弃待定流程，已保存选择换发 binding_id。

来源或凭据头不符返回 403，查询串返回 404，格式或选项有误返回 400。409 表示流程、绑定号已失效或状态冲突。503 的 `error` 为 `AUTHORIZATION_FAILED`、`CONFIRM_FAILED`、`UNLINK_FAILED`、`BINDING_UNAVAILABLE` 或 `BINDING_UNCONFIRMED`。失败或失联撤下旧结论，手动 GET 核实，不自动补发。存储失证后本进程停用绑定读写，须核实原存储再重启，股票控制仍独立。

沿用单用户独占目录。在库文件旁仅保存 `<库文件名>.binding.json`，例如 `{"version":1,"source":"IBKR","option_id":"IBKR-DEMO-2"}`。原子替换或删除并同步目录，独立读回核符后才确认。新库不得沿用孤立配置。重开旧库缺文件视为未绑定，非法或不可读文件禁止覆盖。须将配置与该库一同保管，无法识别停服期间整份有效文件被换回旧版或被删除。回退先停用设置页和服务，隔离独立配置，再撤接口，保留交易库。

获准后独占回环端口 8765，串行执行 `python -B -m pytest -x -vv --tb=line -p no:cacheprovider tests/personal/test_binding_proof.py tests/personal/test_binding_http.py tests/personal/test_broker_binding.py`。

## 两来源合成回报

在工作台选择「合成回报」→「读取样本」。同源无参 `GET /api/broker-reports` 一次返回 [IBKR 和 TIGER 两套本地固定样本](broker_reports.md#工作台只读字段)。四份股票回报须全部核符原委托，逐行返回核对状态、每股原限价和成交价。页面切源、换语只使用本次结果。请求不接受来源选择或上传。读取、转换或核对失败返回 HTTP 503 和 `{"error":"BROKER_REPORTS_UNAVAILABLE"}`，页面清除两份旧值。期权只读，交易保持禁用。回报独立于模拟账户、费用和策略盈亏。

获准后从仓库根串行运行以下专项。第一项核独立计划的取得顺序和四次收件。第二项在已有持仓的临时回环服务上核错绑、越限、恢复、当前引擎连接的 SQL 与交易入口调用。第三项独占 8765，启动 API 子进程，在暂停新库核实两来源各六行，独立只读连接复核订单、账头、流水和提交变化。自动步进与常规状态轮询另计。双语宽窄屏步骤见[页面说明](../../apps/web/personal/README.md#合成券商回报)。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_demo.py::test_broker_reports_plan_before_packets tests/personal/test_demo.py::test_broker_reports_fail_closed tests/personal/test_http.py::test_http_broker_reports_isolated
```

## 美港期权只读回放

同源无参、无请求体的 `GET /api/option-replay` 保留 [report()](../../tools/option_replay/__main__.py) 全部字段，仅在 HTTP 响应中增加 `contracts[].stress`。四条[固定合成历史](../options/lifecycle/README.md)依次为 US-C、US-P、HK-C、HK-P，各 4、9、4、9 步。金额为本币整数分。张数、乘数、每张交割股数分列。两地 PUT 的第 5 步按 `target` 冲回第 4 步，原行以 `reversed_by` 反指，第 6 步另计。缺件、错绑或账值矛盾时返回 503 和 `{"error":"OPTION_REPLAY_UNAVAILABLE"}`，调用方应清除整批旧值。

`stress` 沿用 [TerminalStress](../options/lifecycle/stress.py) 的字段。`net_shares` 为计入冲回后的交割净股，`points` 固定按执行价的 90%、110% 排列。每点的 `spot_minor` 为每股价格，`pnl_minor` 为该历史的现金净变动加净股估值，均用 `currency` 指定的 USD 或 HKD 分。仅重估已交割净股，不推断新行权，不计入策略盈亏。

每次读取在可写临时盘 `/tmp` 新建并清理 SQLite 页游标，不传入股票库或引擎。与券商样本、交易账和策略绩效分开，期权保持禁用。沿用串行服务，核对股票账时先暂停自动步进。仅在获准、独立监护就绪的指定隔离环境中从仓库根逐市执行，独占回环端口 8765。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_option_replay.py -k US
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_option_replay.py -k HK
```

## 期权买方单腿只读试算

同源 `GET /api/option-trial/US-C`，末段严格限 `US-C`、`US-P`、`HK-C`、`HK-P`。美港各选看涨或看跌一张，无查询串或请求体。每次从[固定样例](../../fixtures/synthetic/options/long-only.json)取当路起点及四档双边报价，间隔一秒，调用 [long_only_trial](../options/long_only.py)。与历史回放分开，不读取股票配置、下单或写交易账。股票配置仍拒绝四路期权。

200 返回 JSON，禁止缓存。顶层沿用 `Trial`，另含 `environment="SIMULATOR"`、`account_id="A"`、`live_enabled=false`、`allow_options=false` 和 `initial_cash_minor=1000000`。核对 `route` 与选择一致，`status` 固定为 `OPTIONS_DISABLED`。

- `currency` 为 USD 或 HKD，所有 `*_minor` 均为本币整数分。`segments[]` 按时段排列，`session` 是市场当地日期和开段时分组成的数组，无有效时段为 `null`。`quote_ids` 依次列出所用报价号。
- `outcome` 为 `INSUFFICIENT_DATA` 时无法判断，`NOT_TRIGGERED` 表示未触发。其余均已触发（第二笔中价涨幅严格超过 100 基点）。`NO_ENTRY` 缺买价，`INSUFFICIENT_CASH` 含费余额不足，`CLOSED` 已平，`OPEN` 缺平价，`OPEN_FEE_SHORTFALL` 平仓费用不足。
- 每段 `entry_minor`、`exit_minor` 为买入卖一价、平仓买一价，按每报价单位计，未成交的一侧为 `null`。价款按权利金乘数 `multiplier` 计算，每次成交收费 100 分。`shares_per_contract` 仅列每张交割股数，无交割。段内及顶层 `fees_minor`、`cash_minor`、`net_minor` 分别是该段或全程费用、期末余额和扣费净损益。顶层 `open_contracts` 为未平张数，未平时为 1，该段和全程净额均为 `null`，显示未知。

来源不符返回 403，合法路径带请求体或传输编码返回 400，非白名单路径、查询串或同源 POST 返回 404，以上正文为 `{}`。样例文件缺失、校验失败或范围错绑返回 503 和 `{"error":"OPTION_TRIAL_UNAVAILABLE"}`。失败或切换合约时撤下旧值。获准后在隔离环境独占回环端口 8765，从仓库根执行以下专项。

```sh
python -B -m pytest -x -vv -s -p no:cacheprovider tests/personal/test_option_trial.py
```

## 首帧模型判断（Console 只读约定）

`GET /api/state` 和成功的 `POST /api/control` 快照共用顶层 `first_frame`。以下为美股首帧样例。

```json
{"route":"US-S","at":"2026-03-09T13:30:00.000Z","currency":"USD","model":"offline","action":"BUY","min_move_bps":101,"price_minor":1000,"reference_minor":990}
```

- `at` 是首帧报价 UTC（毫秒）。`price_minor` 与合成前收 `reference_minor` 为本币整数分。港股为 `HK-S`、`HKD`、`2026-03-09T05:00:00.000Z`、2000 和 1980。阈值 `min_move_bps` 为当时整数基点，0 至 10000，零有效。两市 `offline` 在 101 预期 BUY，102 预期 HOLD。`hold_only` 两档均为 HOLD。
- `action` 仅为当次离线模型的 BUY 或 HOLD。HOLD 为观望，无开仓单，之后仍可能有空仓卖出拒单。BUY 的执行结果沿用首笔同市场、同报价时点的 BUY 订单和原成交校验，分别显示 REJECTED 及原拒因、FILLED 或未决。未决时可已有订单但尚无 MARK。后续报价、卖出和当前配置都不能替代首帧依据。
- 尚无首帧或旧库缺证时为 `null`，旧服务缺键同样显示未知。不得从订单、事件或新配置补算。畸形或冲突快照按原异常路径撤显。无新增请求或可写字段。

仅在 [固定合成行情](../backtest/personal.md) 的下标 0 取已校验的策略方向，该处与模型输出一一对应。前收取自同一只读行情记录。观望与首笔 MARK 同事务保存，买入判断与原订单在 T1 同事务保存。后续读取、改配置及恢复均不调用模型补写。该约定依赖当前固定行情和开仓策略，若变为动态行情或增加首帧策略过滤，需要从上游直接取得当次模型的输入与输出。

获准后从仓库根分项复核，末项需要本地回环。均 **NOT RUN**。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_first_frame.py -k 'not test_first_frame_http'
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_demo.py::test_opening_quote_age tests/personal/test_demo.py::test_restart_never_resends tests/personal/test_demo.py::test_open_model_error_before_submit
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_first_frame.py::test_first_frame_http
```

## 首帧报价时效

开仓时，内部合成回放提供一次判定时点 `decision_at`，默认与信号和报价同刻。控制接口、配置和启动参数均不接收该值。报价原文、信号所属帧、订单键与 MARK 沿用原时点。各阶段在账户事务内重读持仓，按判定时点复核时效。网关 ACK 和成交回报均须匹配该时点。延迟成交时同事务先记原报价 MARK 再记 BUY，同刻仍先 BUY 后 MARK。旧库缺判定字段仅按同刻核对，不能用回报反推或补写判定时间。

获准后在仓库根运行 `python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_demo.py::test_opening_quote_age tests/personal/test_demo.py::test_opening_clock_recovery`。美港各自分库，4999 ms 预期成交一次，重开不重账。此时一秒间隔的下一帧早于成交，继续自动步进须停在 REVIEW。5000 ms 预期 T1 首拒 QUOTE_STALE，提交和撮合均为零，拒单仅留零金额 MARK。另核旧库同刻与延迟成交失证。以上均 **NOT RUN**。

## 显式退出的待验路径

冻结版 `627eb4e6` 的两项测试授权仅适用于原快照。退出增量、页面与新测试另待批准。以下均为手算预期。

1. 美股配置 10 股或港股配置 200 股。用独立新库，在首帧成交后、第二帧前暂停。检查 `allowed_actions` 中的 `exit` 和本次 `exit_id`。改配置、退出请求落库或重开会更换可用编号，普通查询不变。客户端不能传价格或成交回报。
2. 用当前编号显式退出 4 股或 100 股。核第二帧成交、剩余 6 股或 100 股。两案累计费用均为 200 原币分，已实现分别为 −68 美分、2850 港分，胜率为空。同号重复或改量应返回 400。超量用新编号核订单拒因，账与游标不变。
3. 再以新编号退出余股。第三帧后两案各闭合一次，原币现金 999700 分、已实现 −300 分、费用 300 分，胜率为 0%。急停或止损优先，均不得生成卖出单。若退出已受理后丢失确认，HTTP 503 表示结果未知。只读原单和股数预留，禁止自动重试。

许可齐备后，分别核 `tests/personal/test_exits.py`、`tests/personal/test_demo.py::test_http_explicit_exit` 和 `tests/core/test_personal_ledger.py`。HTTP 节点用独立回环临时端口，和冻结版指定端口专项分开。重启对照覆盖同库关闭重开，不能证明断电或共同回退。保全库及日志后逆撤本轮变更，禁止用旧版写含退出记录的库。

## 同服务急停与重启约定

完整页面与纯 API 专项串行使用 `http://127.0.0.1:8765`。页面沿用上文离线入口。单独验收后端时，`--api-only` 使用同一 Desk、引擎与两秒自动步进，静态资源返回 404，无需构建或投送页面。

仅在获准手动启动纯 API 专项时，从 `/src` 按本案阶段择一执行，外层负责持续独占目录和核实原库身份。

- 新案使用独立空 `/work`，执行 `python -B -m backend.personal --api-only --db /work/http.sqlite3 --db-mode new`。
- 同案重开须确认原进程已退出且 `/work/http.sqlite3` 为本案原库，再执行 `python -B -m backend.personal --api-only --db /work/http.sqlite3 --db-mode existing`。

两种服务均等就绪行后再请求。所有 POST 使用同源 Origin 和 application/json，不重试。下方 pytest 回环专项自行管理服务，勿预先启动。

保存向 `POST /api/control` 发送 `{"action":"configure","base_config":…,"config":…}`。看见已确认配置后首次编辑时，固定整份原值为 `base_config`，`config` 是拟保存的整份新值。旧库七字段原值按读取结果传递，缺阈值与显式零不同。轮询或刷新不得给旧草稿换基线。

服务端在同一写事务中先核权限，再按启动相同规则逐键逐值比对原值，匹配后仍须通过原市场与止损限制。旧页面缺基线、非法基线或无权保存返回 `400 CONTROL_DENIED`。原值已变返回 `409 CONFIG_CHANGED`，不覆盖配置、不改变状态或账本。重新读取、核实并重新编辑后才能另行保存，不重发旧草稿。

启动和继续均向 `POST /api/control` 发送 `{"action":"start","config":…}`。`config` 必须逐字段复制点击时页面展示的已确认配置（上方八字段示例，旧库七字段按原样传递），不得代入草稿或较新的内部快照。服务端在同一写事务内核权限、配置键集及值，再按原止损规则恢复。启动不会保存传入配置。

- 成功回包的配置必须与请求一致。若直接触发 `STOP_LOSS`，仍按停机处理。
- 配置已变更返回 HTTP 409 `{"error":"CONFIG_CHANGED"}`，保持暂停，不推进或记账。刷新核实后由用户重新决定，不自动重发。
- 旧版仅发 `action` 的启动请求、非法配置或无权操作返回 HTTP 400 `{"error":"CONTROL_DENIED"}`。页面与服务须同版投送。

急停在提交前因参数或权限被拒时返回 400 `CONTROL_DENIED`。若停机已提交但无法核实回执快照，保留停机记录，返回 503 `STOP_UNCONFIRMED`。页面按回执未知处理，只读核实当前状态，不补认或重发急停。

1. 美股默认新库读 `GET /api/state` 核 PAUSED、SIMULATOR/A 和双关。按上方约定发送一次启动请求。只读轮询至 RUNNING 中有一笔 FILLED、10 股和一笔同单成交，立即发一次 `{"action":"stop"}`。只认该请求直接返回的 200、STOPPED、`stop_reason="STOP"` 和空 `allowed_actions`。若已自动止损或失联，不能据后读补确认。
2. 另库启动后不发 stop，默认第四帧预期 STOPPED、`stop_reason="STOP_LOSS"`、末价 950 美分。两案均以停机快照内同市场 `quotes[-1].at` 为估值截至时间，保留 10 股，预留 0，现金 989900 美分。页面换语言及刷新只读，不重发控制。
3. 跨过下一步进周期，后读须与停机快照一致。停机后 start 和 configure 应返回 400、`{"error":"CONTROL_DENIED"}`。原进程退出后再开同库，仅对账日志可新增 RECONCILED。复核原订单、成交键、标价序列、费用、持仓、现金、指标与停机原因，不以日志时间代行情时间。

纯后端[回环专项](../../tests/personal/test_http.py)从仓库根串行运行，独占容器内 127.0.0.1:8765，由测试自行启动和回收服务子进程。独立监护须覆盖父进程和全部子进程，未获准不得运行。无需页面、Node、浏览器或字体。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/test_http.py
```

`test_http_stop_and_restart[STOP]` 与 `[STOP_LOSS]` 在停机后用新只读连接留存原单、账头和逐行流水，原服务退出后复核，再由新进程重开同库。另用 `test_http_stop_before_opening` 在首个买入机会前停机，核零单零账。若未赶上指定窗口则该例失败，不补发。只覆盖独占端口、自动步进及确认停机后的进程重开，不证明断电恢复、运行中撤单或平仓。

## 独立离线回测

主循环在分派请求前独立读取运行状态。若此时读取失败，循环可能退出，排队请求可能收不到响应。以下 400 和 503 仅适用于已进入同源 `POST /api/backtest` 处理的请求。

处理器先验[两市股票参数](../backtest/offline.md)，坏参返回 400 `INVALID_BACKTEST`，此步骤不读库。参数合法后仅读取 `demo` 原件，校验摘要、配置和运行状态，不重算或写入账户账。模拟器处于 `RUNNING` 或处理期间状态不可判时，在加载 bt 前返回 503 `BACKTEST_ENGINE_UNAVAILABLE`。该码也用于引擎不可用，不能据此断定缺包。服务不会自动暂停或重试。若模拟仍在运行，请确认暂停后手动重试。

离线函数只接收本次参数，成功返回 `mode="BACKTEST"`、原配置和分币指标。回测的闭合样本只用于研究统计。模拟退出仅复用撮合计算，不采用回测订单。主循环独立判断到期步进，控制回执和交易步骤仍按原规则核账。

`test_http_offline_backtest_isolated` 在暂停状态分别核两市盈利、美股闭合亏损与港股无闭合样本。回测与控制的请求体互换均应拒绝。用独立只读连接的 `PRAGMA data_version` 与前后 HTTP 快照核此窗口无账户提交。读证只覆盖提交变化，代码中的调用边界另作静审。

## 调用与验收

- [Alpha](../backtest/personal.md) 的 frame(route, index, config) 给出 UTC 毫秒 Z、原币分及结构化信号。控制请求中 pause、stop 只传 action，start 另传 config，configure 另传 base_config 和 config，exit 另传 exit_id 和 qty。成功响应与状态读口同形，均含 environment、account_id、live_enabled、allow_options、allowed_actions、status、config、quotes、orders、accounts、fills、metrics、logs。每次按持久状态重验，返回丢失先查状态。
- [Core](../core/personal.md) 同连接 initialize、post、mark 和 snapshot。各币期初均为 1000000 分。原模拟源零手续费，演示单独计每笔成交 100 原币分合成费用，签发前留足费用。按策略及原币报告，未平仓胜率为空，不汇总换汇。
- 两个成功快照均在 `accounts[]` 分列总现金 `cash_minor`、其中预留 `reserved_minor` 和股数 `shares`。未决保留原预留，不重复扣减现金。持仓后遇 `INVALID_QUOTE`，`valuation_invalid=true` 与 REVIEW 同笔保存。`metrics[]` 的 `net_minor`、`return_bps`、`max_drawdown_bps` 均为 `null`，已付 `fees_minor` 保留。零值仍为数值 0。只展示 `quotes[]` 中截至原 `at` 的已核报价，不用日志时间生成 MARK，不推进游标。重启不恢复旧估值。
- 对没有失效标记的旧版库，持仓且处于 REVIEW 时保守地将估值视为未知。旧 STOPPED 仅在留存日志可辨认时回填停机原因。新记录独立保存原因和失效标记。
- [Console](../../apps/web/personal/README.md) 接落库读口。以下是下标 3 触发 500 bp 停机时的**手算预期**。

|市场|持仓|现金|净盈亏|收益率|费用|胜率|最大回撤|
|---|---:|---:|---:|---:|---:|---|---:|
|US-S|10|9899.00 USD|−6.00 USD|−0.06%|1.00 USD|无平仓|0.07%|
|HK-S|200|5999.00 HKD|−201.00 HKD|−2.01%|1.00 HKD|无平仓|2.78%|

指定隔离内的待运行命令如下。

```sh
python -B -m pytest -q -p no:cacheprovider tests/personal/test_demo.py tests/backtest/test_personal.py tests/core/test_personal_ledger.py
(cd apps/web && node --test personal/state.test.mjs)
```

[验收节点](../../tests/personal/test_demo.py) 覆盖限额、仓位、费用余量、异常信号、持仓后坏价、末帧收紧止损、急停、丢 ACK、重复回调、READY / ATTEMPTED / CONFIRMED 重启、账本缺行和本地控制接口。重启对照用进程内分段退出和同库重开，无法证明断电持久性、共同回退或外部监护。页面仍需独立实测。

回退先停止模拟、保全原库和日志并核清未决，再撤下本入口及对应模块增量，恢复原版。禁止用旧入口写本版专用库。风险边界见 [ADR 0005](../../docs/adr/0005-personal-simulator.md)。
