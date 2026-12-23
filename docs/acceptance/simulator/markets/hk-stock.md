# HK-STOCK · HK-S · hk-eq-2

HK_SYNTH，SIM-HK-EQ，香港合成时段，HKD 每股，100 股一手，最小 5 港分。3 月 9 日 D2-HK-S-lunch 午休及 am-to-pm 跨段均拒绝。D2-HK-S-reopen 在 05 时 UTC 可读。另查半日市。Q-HK-S 为 2 手 200 股，每股 2000 分。

|用例|独立预期与观测范围|
|---|---|
|HK-S-bad-qty / OFFTICK / currency|199 股报 QUANTITY_INVALID，1999 分报 TICK_INVALID，错币种报 BINDING_MISMATCH|
|HK-S-STALE-CALL / REVOKE|报价满 5000 毫秒拒绝。跨路由撤权且缺时先报 CLOCK_UNTRUSTED，旧版三次均 POLICY_MISMATCH|
|HK-S-FULL|网关成交 200 股。同单核账现金 600000、持仓 200、预留 0|
|HK-S-LOST / CANCEL|100 股乘 1995 分，现金 800500、持仓 100、预留 200000。先核香港切面，释放 200000 一次，美元预留保持 6000|

同单正例按 `CHAIN HK-S-FULL`、`HK-S-LOST` 和 `HK-S-CANCEL` 查 T1、T2、BOOKED 和最终计数。每笔同源调用、接受、成交和入账均须为 1。未接受的旧 ACK 直投仍须拒绝，旧 OMS 保留 400000。拒绝与重放不得新增敞口。

`X1-HK-S-FIRST` 先记本币部分成交，重复两次后异载冻结。保留首笔 HKD 账和另一市场全额占用。无独立接受证明须报 MISSING_ACCEPTANCE。双撤逆序报 RELEASE_ORDER，本币多一分报 CASH_MISMATCH，冻结时保留已核前缀及积压。

本行 38 项与跨市场两项分别索引。送审与合后按[同单及负例说明](README.md)分列，未复核前不放行。
