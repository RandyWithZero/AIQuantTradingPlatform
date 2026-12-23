# US-STOCK · US-S · us-eq-2

SYNTH，SIM-US-EQ，纽约合成时段，USD 每股，整股，最小一美分。D2-US-S-winter 与 D2-US-S-dst 分别在 3 月 6 日 14 时 30 分及 9 日 13 时 30 分 UTC 可读。开市前、收市及半日市边界拒绝。Q-US-S 为 10 股，每股 1000 分。

|用例|独立预期与观测范围|
|---|---|
|US-S-4999 / 5000 / STALE-CALL|4999 毫秒可预留 10000，5000 毫秒报 QUOTE_STALE，临调用拒绝保留原额|
|US-S-OFFTICK / HIGH / CHANGED|1000.5 分格式拒绝，1001 分超单笔上限，新单报 LIMIT_EXCEEDED。已预留单同键改价或改至 9 股报 INTENT_CONFLICT|
|US-S-FULL|网关成交 10 股。同单核账现金 90000、持仓 10、预留 0|
|US-S-LOST / CANCEL|4 股乘 999 分，现金 96004、持仓 4、预留 6000。较旧 995 分样例少 16 分。撤中成交后独立核清才释放 6000 一次|

同单正例按 `CHAIN US-S-FULL`、`US-S-LOST` 和 `US-S-CANCEL` 查 T1、T2、BOOKED 和最终计数。每笔同源调用、接受、成交和入账均须为 1。未接受的旧 ACK 直投仍须拒绝，旧 OMS 保留 10000。拒绝与重放不得新增敞口。

`X1-US-S-FIRST` 先记本币部分成交，重复两次后异载冻结。保留首笔 USD 账和另一市场全额占用。无独立接受证明须报 MISSING_ACCEPTANCE。双撤逆序报 RELEASE_ORDER，本币多一分报 CASH_MISMATCH，冻结时保留已核前缀及积压。

本行 38 项与跨市场两项分别索引。送审与合后按[同单及负例说明](README.md)分列，未复核前不放行。
