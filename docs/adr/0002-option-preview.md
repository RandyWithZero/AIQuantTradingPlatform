# ADR 0002 · 期权元数据与拒绝路径

修订草案 0.4，依赖 [ADR 0001](0001-simulator-contracts.md)。期权只允许在无副作用的纯解析器中验证。保持 `allow_options=false`，禁止创建可交易意图、预留、授权或 outbox。

[预览结构](../../contracts/v1/option-preview.schema.json)只描述合成 SYNTH-CALL。qty 为正整数张数，qty_unit=CONTRACT。strike 为 USD/股，premium 为每报价单位的 USD，两位小数。expiry 为有效合成 UTC 日历日期。multiplier 为每张对应的正整数报价单位数。deliverable 明示每张实际交割的 instrument_id、正整数 qty 和 SHARE。两者不可互推，无默认 100。示例一张、权利金 1.00、乘数 100，名义权利金为 USD 100.00，交割为 100 股。调整为 75 股仍可解析，不能改算为 75 美元或推定为标准合约。含现金或多资产的组合超出结构，拒绝并保留原文。

先检查范围和版本。预览及提交入口识别 OPTION 后进入专用结构检查，缺失、零、负数或非整数乘数为 OPTION_MULTIPLIER_INVALID，缺失、空或不支持的交割物为 OPTION_DELIVERABLE_INVALID。两者均错时乘数优先，诊断保留两项。其余结构错误 SCHEMA_INVALID。完整元数据仍返回 OPTIONS_DISABLED。直接向股票事件流投递 OPTION 必须拒绝。禁止为观察校验错误而打开开关。

预览的环境、账户、身份、来源、权限及版本取自入口上下文，按 ADR 0001 先核范围再核版本。预览对象不内嵌这些字段。依次判断乘数、交割物（包括交割单位）、其余结构、禁用。顶层 qty_unit 缺漏或非 CONTRACT、顶层 currency 非 USD 均为 SCHEMA_INVALID，股票通用入口保留 UNIT_INVALID 和 CURRENCY_MISMATCH。乘数缺失、交割为空且顶层单位错误时，依次记录 OPTION_MULTIPLIER_INVALID、OPTION_DELIVERABLE_INVALID、SCHEMA_INVALID，首码取第一项。不可使用校验库首条错误代替业务优先级。3 张 × 1.25 USD × 37 = 138.75 USD，75 股/张对应 225 股，仍返回 OPTIONS_DISABLED。

股票入口直接收到 OPTION、预览拼接意图 ID、附同摘要授权投影或异常后重放均不得进入 T1 放行。预览无写权限，所有入口先完成校验，再原子提交允许的状态。异常整体回滚，保留独立拒绝审计，禁止留下可领取意图、授权、预留、提交 outbox、尝试、网关调用或有效提交。不得借回滚打开开关。此处澄清未发布草案，已发布首码或优先级变更须升主版本。

未持仓指派、部分指派或其他不支持的回调先隔离，按 N + source + 原始事件 ID 去重，同内容仅生成一次 UNSUPPORTED_ASSIGNMENT 事件和报警，逐次审计投递。异内容冲突升级，标识不稳定则冻结对账。不得凭回调创建期权、股票或现金变动。迟到的已知股票成交单独处理。

在仅预览的合成配置中，同一未支持指派投递两次，按可信来源和原始 ID 保留首个摘要。两次各写投递审计，只有一个 UNSUPPORTED_ASSIGNMENT 和一条对应报警。相同 ID 改内容另报 ASSIGNMENT_CONFLICT 并保留原映射。无股票授权链时，迟到股票回报独立隔离并完成收件处理。该路径没有交易任务、结算或授权副作用。报警仅在模型内可观察，不代表已接通产品通知渠道。

将来支持调整合约、行权或指派需新版本、交割篮子与生效日、生命周期和补偿分录、风险专项与独立复测。撤回时移除预览入口并保留隔离记录，不改交易开关。
