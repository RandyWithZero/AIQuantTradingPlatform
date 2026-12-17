# US-STOCK · US-S · us-eq-2

SYNTH，SIM-US-EQ，纽约合成时段，USD 每股，整股，最小一美分。D2-US-S-winter 与 D2-US-S-dst 分别在 3 月 6 日 14 时 30 分及 9 日 13 时 30 分 UTC 可读。开市前、收市及半日市边界拒绝。Q-US-S 为 10 股，每股 1000 分。

|用例|独立预期与观测范围|
|---|---|
|US-S-4999 / 5000 / STALE-CALL|4999 毫秒可预留 10000，5000 毫秒报 QUOTE_STALE，临调用拒绝保留原额|
|US-S-OFFTICK / HIGH / CHANGED|1000.5 分格式拒绝，1001 分超单笔上限，新单报 LIMIT_EXCEEDED。已预留单同键改价或改至 9 股报 INTENT_CONFLICT|
|US-S-FULL|网关成交 10 股。Core 独立对照现金 90000、持仓 10、预留 0|
|US-S-LOST / CANCEL|4 股乘 999 分，现金 96004、持仓 4、预留 6000。较旧 995 分样例少 16 分。撤中成交后独立核清才释放 6000 一次|

**BLOCKED**。原始网关响应在 OMS 无有效映射，保留 10000。独立账本余额不能归给该响应。参见[交接与复测条件](README.md)。
