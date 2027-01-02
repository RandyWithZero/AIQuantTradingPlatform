# ADR 0007 · 个人版合成券商绑定

提案，待接线、风控及独立复核。遵循 [ADR 0005](0005-personal-simulator.md) 的单用户串行边界。绑定仅表示本地演示选择。回报页切源不改变绑定，绑定也不切换回报或订单路由。沿用股票回报来源白名单和模拟器 Config 校验。订单 Broker 仍只装配 LOCAL_SIM。新增的 Authorization 只有 authorize、confirm、unlink，不能签发或交易。禁止 SDK、地址、真实账户、Paper 和真实授权。

## 调用约定

服务端为每个独占工作台保留一个 backend.personal.broker_binding.BrokerBinding(config, saved=..., persist=...)。从受信设置取得 Config，仅允许 SIMULATOR/A、股票和双关。每家一个可替换的本地适配器。authorize() 返回仅存在服务端内存的 LocalGrant，confirm(grant, option_id) 和 unlink(option_id) 必须明确返回 True。未确认授权在取消、超时或退出时丢弃。真实接入须另立决策。

Relay 后续接同源回环 GET /api/broker-binding 到 status()，POST 同路径到 apply(command)。只收唯一键 JSON 对象，严格限下表字符串字段。禁止额外字段、查询参数、任意账号和凭据输入，不记录请求、响应、授权对象或底层异常。只回固定错误码。禁止从 HTTP 调用构造器或传入适配器、存储、时钟。

| action | 其余必填键 | 成功状态 |
| --- | --- | --- |
| authorize | source | UNBOUND → CHOOSING，返回 choices 和 flow_id |
| select | source, flow_id, option_id | CHOOSING → CONFIRMING，换新 flow_id，固定选项 |
| confirm | source, flow_id, option_id | CONFIRMING → SIMULATED，返回 binding_id |
| cancel | source, flow_id | 两个待定状态 → UNBOUND |
| unlink | source, binding_id | SIMULATED → UNBOUND |

source 仅 IBKR 或 TIGER。只展示服务端返回的 option_id 与 label。flow_id 和 binding_id 供本进程比对陈旧请求，均无交易权限。授权起 120 秒内有效，选户不续期。确认前消费流程，重复确认、错源或错选项拒绝。换户先解除。受信服务串行处理，禁止跨工作台共享流程。响应始终带 synthetic=true 及 connected、trading_enabled、live_enabled、allow_options 四个 false。saved 单列，表示已保存当前模拟选择。仅 SIMULATED 可显示“模拟绑定”。失证须撤显并重新读证，禁自动重试。

## 保存与撤回

Relay 的独立设置存储只保存 {"version":1,"source":"IBKR","option_id":"IBKR-DEMO-1"} 这类精确白名单记录。缺记录为 None。禁止将展示标签、流程、授权引用、交易字段或整个响应落库。persist(record) 负责原子替换或以 None 删除，提交并独立读回一致才返回 True。未接存储时只在内存演示，saved=false。写入结果不明时停用该实例，仅凭可信存储重新取证。重启仅从已验记录恢复模拟选择，重新分配 binding_id，绝不恢复待定流程或交易权限。非法记录和不可读存储均须拒绝恢复，禁止按空记录覆盖。

旧库缺此配置时保持未绑定，无需迁移交易库。回退先停用设置入口、丢弃待定流程，再逆撤本增量，隔离独立设置记录。保留既有回报、模拟账户、订单、账本和开关。
