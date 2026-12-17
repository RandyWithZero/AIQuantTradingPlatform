# HK-STOCK · HK-S · hk-eq-2

HK_SYNTH，SIM-HK-EQ，香港合成时段，HKD 每股，100 股一手，最小 5 港分。3 月 9 日 D2-HK-S-lunch 午休及 am-to-pm 跨段均拒绝。D2-HK-S-reopen 在 05 时 UTC 可读。另查半日市。Q-HK-S 为 2 手 200 股，每股 2000 分。

|用例|独立预期与观测范围|
|---|---|
|HK-S-bad-qty / OFFTICK / currency|199 股报 QUANTITY_INVALID，1999 分报 TICK_INVALID，错币种报 BINDING_MISMATCH|
|HK-S-STALE-CALL / REVOKE|报价满 5000 毫秒拒绝。跨路由撤权且缺时先报 CLOCK_UNTRUSTED，旧版三次均 POLICY_MISMATCH|
|HK-S-FULL|网关成交 200 股。Core 独立对照现金 600000、持仓 200、预留 0|
|HK-S-LOST / CANCEL|100 股乘 1995 分，现金 800500、持仓 100、预留 200000。先核香港切面，释放 200000 一次，美元预留保持 6000|

**BLOCKED**。原始网关响应在 OMS 无有效映射，保留 400000。独立账本余额不能归给该响应。参见[交接与复测条件](README.md)。
