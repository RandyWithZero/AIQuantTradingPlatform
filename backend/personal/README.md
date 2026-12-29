# 个人版合成演示 · 集成约定 v1

从仓库根目录启动 `python -B -m backend.personal --db /work/demo.sqlite3`。仅限已获准的本地隔离环境、单进程和新建专用目录。重启复用同一文件。只监听 127.0.0.1:8765。初始暂停，固定 SIMULATOR/A，live_enabled 和 allow_options 恒为 false。无外部模型、券商及账户连接。以下为本分支内部接线，模块若已有等效接口，由集成端适配。

- Alpha 提供 `backend.backtest.personal.frame(route, index, config)`。从 0 起，结束返回 None，否则返回字典，含 `at`（UTC 毫秒 Z）、`price_minor`（正整数分）、`signal`（结构化字典，含 action BUY/HOLD 与 qty 股数）。US-S、HK-S 分别用 1、100 股为单位，价格步长 1、5 分。配置见下。异常拒绝出单，信号无执行权限。
- Core 提供 `backend.core.personal.initialize(db)`、`post(db, fill)`、`snapshot(db)`。db 为同一 sqlite3.Connection，由 Relay 开始和结束事务。原币初资各 1000000 分。fill 含 strategy、route、currency、order_id、execution_id、at、qty、price_minor、fee_minor，首段 BUY 全成。以成交键去重，同号异文拒绝。snapshot 字典含 accounts、fills、metrics，均为数组。账户含 currency、cash_minor、shares。指标按 strategy 和 currency 分列 net_minor、return_bps、fees_minor、win_rate_bps、max_drawdown_bps，缺值用 null。
- Console 在 `apps/web/personal/` 提供入口。相同来源 GET /api/state 和 POST /api/control 均返回 JSON，含 status、config、quotes、orders、accounts、fills、metrics、logs、live_enabled、allow_options。POST 仅 application/json，动作 `{"action":"start"}`、pause、stop、configure，configure 另带 config。status 为 PAUSED、RUNNING、STOPPED、COMPLETE、REVIEW。仅暂停时配置，急停锁定，重启先只读核对。订单含 order_id、strategy、route、currency、at、qty、price_minor、status、reason。行情含 route、at、price_minor。日志含 code、at。

首段默认配置如下。金额均用原币整数分，百分比用整数基点。

```json
{"strategy":"demo","model":"offline","route":"US-S","qty":10,"max_shares":200,"max_order_minor":500000,"stop_loss_bps":500}
```

Relay 串行管理自动步进及控制，保留原意图、风控决定、尝试和模拟器原回调。先持久化尝试，后送原模拟器。重启按原引用复核，原件不全停在 REVIEW，禁止盲重发或另释。美港期权分项保留禁用，不能用预览代替成交验收。
