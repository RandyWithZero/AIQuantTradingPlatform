# ADR 0005 补充提案 · 个人版显式减仓

基于 #110 冻结版 627eb4e6。待 Core、Console 对齐及 Shield、Audit 复核。仅 SIMULATOR/A 双关、独占合成库，原 BUY 及 market-v2 不变。新增代码未经运行批准。

## 调用

有至少一帧已核行情、无未决单且 PAUSED 时，快照 allowed_actions 增加 exit，顶层 exit_id 为服务端给出的单次不透明字符串。其他状态不允许退出。仅在用户明确提交时发送一次同源 POST /api/control，例如

```json
{"action":"exit","exit_id":"<原快照 exit_id>","qty":4}
```

数量为正整数股，港股整百。一次请求只减当前市场持仓，价格、方向、费用、策略、授权均不可传。成功响应同 GET /api/state。按 orders[].exit_id 核本次 SELL 及对应成交，成功为 FILLED。空仓 NO_POSITION、超量 INSUFFICIENT_SHARES、限额 LIMIT_EXCEEDED、无后续帧 NO_NEXT_QUOTE 时 REJECTED，账与游标不动。旧号、错形或禁控返回 400。失联只查原号，禁止重发。急停和止损均留仓，不隐式退出。

orders[].side 为 BUY 或 SELL，旧 fills 无 side 按 BUY，SELL 成交沿原九字段加 side="SELL"，qty 为正股数。Core 同连接 post(db, fill)、snapshot(db)、mark(db, quote)，沿用原币整数分。metrics 新增 realized_minor、closed_trades，未闭合 win_rate_bps 为 null。accounts[].shares 含未决卖出冻结股，reserved_shares 另列，不重复扣减。

退出已受理后，若写入已提交但响应快照读取失败，返回 HTTP 503 和 `EXIT_UNCONFIRMED`。保留首错异常链，不重读、不改写已提交状态。客户端只用 GET /api/state 按原 orders[].exit_id 对单，不能拿新快照顶层编号重发。按原币分复核卖前现金加成交净入款及累计费用。10 股卖 4 股的美股例中，现金应从 989900 增至 993872，费用从 100 增至 200，余 6 股、冻结 0。

获准后定向核 `tests/personal/test_demo.py::test_http_exit_committed_read_failure` 和 `test_http_stop_exit_order[stop]`、`test_http_stop_exit_order[exit]`。两个请求分别排入本地串行服务，先处理 STOP 则退出在受理前被拒，先处理退出则 STOP 保留余仓。测试使用回环临时端口、同库关闭重开和独立只读连接，未覆盖断电或并行写者。

## 执行边界

继续由原策略 frame 生成行情，只有 HOLD 后续帧可承接显式退出。当前或下一帧已触发止损时优先停机。原 market-v2 的 Order.screen_at、StockIssuer 和源账仅支持 BUY，禁止以买单伪装卖单。减仓仅复用本仓 micro.estimate 的合成卖出撮合公式，按下一帧价格减两个最小价位，费用每单 100 原币分。禁止消费离线回测的成交或账户。另审此本地边界，不宣称 SIM-03 支持 SELL。

先落 READY 并冻结股数，再落唯一 ATTEMPTED，核持仓、原决定与本帧后才模拟成交。CONFIRMED 原件落库后同事务记账、解冻及推进一帧，仍暂停。重启只核原件，未决保留冻结转 REVIEW，已确认仅续记一次。回退先停模拟、保全原库和未决，撤入口后逆撤增量，旧版不得写新库。
