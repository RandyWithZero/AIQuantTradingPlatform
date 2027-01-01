# AIQuantTradingPlatform

[离线启动 / Offline setup](ops/personal/README.md) · [后端与恢复 / Service and recovery](backend/personal/README.md) · [工作台 / Desk controls](apps/web/personal/README.md)

## 个人模拟工作台

**未实测（NOT RUN），S07 原结果仍为 FAIL。** 现有 Compose 预览与本工作台分开。仅用合成数据和本地模拟器 `SIMULATOR/A`。美港期权只读，未接通 IBKR、老虎或外部模型。

1. **打开工作台。** 本版获准且断网隔离、独立监护就绪后，按离线启动说明构建并挂载同版页面。每市独占一个空的 `/work`，在 `/src` 执行 `sh ops/personal/offline.sh start-new`。等服务就绪后，在同一网络命名空间打开 `http://127.0.0.1:8765/`，在页首选「简体中文」或「English」。
2. **暂停时配置。** 在「策略配置」选美股 `US-S` 10 股，或另开新库选港股 `HK-S` 并手填 200 股（每手 100 股）。选「涨幅阈值」，信号阈值填 101 基点、止损填 500 基点，点「应用配置」并确认。首帧后市场锁定，换模型不会补买。
3. **回放已确认策略。** 基础工作台无需 `bt`。在「策略配置」下方的「当前策略回放 · 只读」核对已保存的 `demo` 参数，点击「回放已确认策略」。回放从首帧空仓开始，不向模拟账户发单。查看结果后直接继续第 4 步，无需运行趋势回测。

   **可选趋势回测。** [离线依赖](backend/backtest/offline.md#引擎与离线依赖)当前未启用，[锁定版本](backend/backtest/requirements.txt)包括 `bt==1.4.1` 和 `ffn==1.4.1`。仅在另获批准、依赖已启用且模拟状态确认为「已暂停」后，才可在「股票离线回测」填写两市股数和阈值，点击「运行回测」。它用另一组分钟线测试 `trend-2-v1`，不发单。失败后不会自动切换引擎或启动策略回放。

4. **查看成交。** 点「自动运行」，在「订单成交」核对买入信号是否成交，在「策略表现」按币种看含费净盈亏。若首帧成交且不干预，第四帧止损的手算预期为美股 −6.00 USD、港股 −201.00 HKD。止损停机保留持仓。
5. **暂停。** 关页不会暂停模拟。要中途暂停，按钮可用时点「暂停」，核实回执和「已暂停」状态。按钮禁用或结果未知时先核实状态，勿重发。
6. **同库重开。** 确认暂停或停机后，按获准流程结束服务。等原进程退出并验明原库 `/work/demo.sqlite3`，再用 `sh ops/personal/offline.sh start-existing` 重开。先看当前状态。若显示「等待对账」(`REVIEW`)，停止操作，保留原库，勿重发。正常重开时，核实事件日志中**本次重开新增**的 `RECONCILED`，逐项比对重启前后的订单号、成交号、持仓、现金和费用。旧记录或日志条数不能证明本次恢复成功。

## Personal simulation desk

**NOT RUN. The original S07 result remains FAIL.** The Compose preview is separate. The desk uses synthetic data and the local `SIMULATOR/A` only. US and HK options are read-only. IBKR, Tiger and external models are disconnected.

1. **Open the desk.** After approval, follow Offline setup to build and mount the matching UI under network isolation and independent monitoring. From `/src`, run `sh ops/personal/offline.sh start-new` with a separate empty `/work` per market. When ready, open `http://127.0.0.1:8765/` in the same network namespace. Select **English** or **简体中文** in the header.
2. **Configure while paused.** In **Strategy settings**, choose US stocks (`US-S`, 10 shares) or use a fresh database for HK stocks (`HK-S`, enter 200 shares in lots of 100). Choose **Price threshold**, set the signal threshold to 101 bps and stop loss to 500 bps, then select **Apply settings** and check confirmation. The first quote locks the market. Switching models cannot trigger a later entry.
3. **Replay the saved strategy.** The base desk works without `bt`. Below **Strategy settings**, check the saved `demo` parameters in **Current strategy replay · Read only** and select **Replay saved strategy**. The replay starts with no position at the first quote and sends no orders to the simulator. Review the result and continue to step 4. You can skip the trend backtest.

   **Optional trend backtest.** The [offline dependencies](backend/backtest/offline.md#引擎与离线依赖) are currently disabled. The [version pins](backend/backtest/requirements.txt) include `bt==1.4.1` and `ffn==1.4.1`. Once these dependencies are separately approved and enabled, confirm the simulator shows **Paused**. Then enter both markets’ sizes and thresholds in **Offline stock backtest** and select **Run backtest**. This tests `trend-2-v1` on a different set of minute bars without placing orders. If the backtest fails, the desk will not switch engines or start a replay automatically.

4. **Check fills.** Select **Start**. Check **Orders & fills** for execution and **Strategy results** for net P&L by currency. With a first-quote fill and no intervention, the expected fourth-quote stop leaves the position open at −6.00 USD or −201.00 HKD after fees.
5. **Pause.** Closing the page will not pause the simulation. Select **Pause** when available and verify both the receipt and **Paused** status. If the button is disabled or the outcome is unknown, check the current state. Do not resend.
6. **Reopen the same database.** After confirming a pause or stop, follow the approved shutdown procedure. Wait for the process to exit, verify the original `/work/demo.sqlite3`, then run `sh ops/personal/offline.sh start-existing`. Check the current status first. If it shows **Reconciliation required** (`REVIEW`), stop all actions, preserve the original database and do not resubmit. On a normal restart, verify the `RECONCILED` entry **added by this restart** and compare order and fill IDs, positions, cash and fees with the pre-restart values. Older entries or the log count alone cannot confirm recovery.
