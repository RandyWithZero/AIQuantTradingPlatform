# QuantLab 个人模拟工作台

仅供指定隔离环境里的本地合成演示。入口和接口同源，禁止外部数据、模型、券商、Paper 或实盘。保持 `live_enabled=false` 和 `allow_options=false`。不改原只读样例。复用 #31 `ed696ebc` 的 `src/locale.ts`、`src/Navigation.tsx`，默认中文，只有语言偏好写入本地存储。

## 集成

沿用 Relay `4052827d` 的内部 JSON 约定、Alpha `a84a6f85` 的策略字段和 Core `8bd01690` 的账本读口。由集成端提供以下入口。

- `GET /api/state` 返回本次一致快照。控制只发同源 `POST /api/control`，使用 JSON `{"action":"start"}`、`pause`、`stop` 或 `configure` 加完整 `config`。每次响应均须包含服务端实际确认的状态。请求被拒时返回非 2xx。
- 响应还需明确 `environment: "SIMULATOR"`、`account_id: "A"`、两个关闭的开关及服务端当前允许的 `allowed_actions` 数组。空数组只读，缺字段、未知环境或错币种清屏停控。服务端每次重验权限与状态，页面不能签发权限。首版内部约定没有发布 OpenAPI，以上授权字段须在集成端核实。
- 页面每两秒读取一次，切到后台时清空，恢复后重新读。请求超时、未确认急停或异常中断均不得视作已停，控制不自动重发。订单和已入账成交用订单号关联，UTC 行情时间取合成事件，不能据此判断实时行情。金额只做整数分到原币的格式转换，策略指标按原基点展示。
- 配套 Relay `90049c66` 的 GET 和 POST 快照。按币种分列总现金和其中预留的 `reserved_minor`，不再次扣减。坏价后 `valuation_invalid=true`，当前净盈亏、收益率和最大回撤均须为 null，显示「未知 / Unknown」。费用、持仓和已核现金仍可见，真实零显示 0.00 或 0.00%。无平仓记录时胜率为横线。历史价和末次估值时间只取本市场已核报价及其 UTC 时点。
- `STOPPED` 按 `stop_reason` 区分 `STOP_LOSS` 和 `STOP`，null 表示原因未知。仅手动急停的直接回执能确认急停请求。停机留仓会持续提示未平仓、估值已停止和止损阈值不保证损失上限。

## 获准后复现

在适用授权、本版材料、独立监护和指定断网 Docker 环境齐备后使用干净副本和既有离线 Web 依赖。在仓库根目录逐步执行，失败即停。

```sh
set -eu
cd apps/web
node --test personal/state.test.mjs
mkdir personal/dist
node_modules/@esbuild/linux-x64/bin/esbuild personal/app.jsx --bundle --jsx=automatic --target=chrome149 --outfile=personal/dist/app.js
cp personal/index.html personal/dist/
cd ../..
python -B -m backend.personal --db /work/demo.sqlite3
```

Relay 集成端须将 `apps/web/personal/dist/` 中的 index.html、app.js、app.css 分别映射到 `/`、`/app.js`、`/app.css`。在同一隔离环境打开 `http://127.0.0.1:8765/`。不单独起静态服务。

## 分项复核

1. 新库初始暂停。中文首开、英文刷新，320 和 1280 像素分别核对双币、UTC、成交号及控制可用性。切换语言不提交操作。美港期权只显示禁用。
2. 分别用新库选 US-S 10 股、HK-S 200 股，应用配置再自动运行。逐笔核订单、风控原因、成交、现金和持仓。对照同一账本的分币净盈亏、收益率、费用、胜率及最大回撤。检查暂停后不继续出单。
3. 缩小持仓或单笔限额，核拒单无新成交、资金不变。止损和紧急停止分开核，急停确认后无新单。由集成测试投递重复回调并重启同库，确认不重复入账、先对账后允许操作。断网、重复点击、权限缺失和迟到响应不得导致自动重发或显示虚假确认。
4. 对照 `tests/personal/test_demo.py` 的同库重启快照，在中文和英文下分别核美港买入后坏价三项未知、历史价时间未推进及费用不变。READY 与 ATTEMPTED 未决时美元总现金 10000.00、其中预留 100.00，港元预留 0.00，均无新成交。页面专项只核输入快照和展示，持久化需由服务端另验。
5. 美股按 700 基点走到第 5 帧，暂停并收紧到 500 后恢复。预期立即止损停机，留仓 10 股，历史报价 9.40 USD，末次估值为 2026-03-09 13:30:04.000 UTC。切换语言、刷新和同库重开后核提示仍在。另用新库买入后手动急停，核原因和止损有别。
6. 回退先停止模拟并保全专用库，撤销页面挂接和界面提交，不删除账本。

## 同服务双语停机回归

仅在本版页面获准、隔离监护就绪后执行。按 ADR 0005，手动急停确认须直接收到 HTTP 200、STOPPED、STOP 和空动作列表。每案使用独立新库，按上文构建并启动完整页面服务，等就绪行。不要加 `--api-only`。在同一隔离环境的 `apps/web` 下，使用已核 `CHROME_PATH` 和动态库路径，执行一案。

```sh
node personal/browser.mjs US-S STOP
```

另三案分别用 `US-S STOP_LOSS`、`HK-S STOP`、`HK-S STOP_LOSS`。脚本只打开固定回环地址。真实点击后以页面自己的 HTTP 读回核首笔持仓。手动案只发一次急停，以直接回执核 STOP。止损案不发急停，核第四帧 STOP_LOSS。核停机留仓、末次估值 UTC、风险提示、英文切换及刷新、切回中文和跨下一步进周期的只读复查。首次失败即停，保全原库和输出，由获准监护流程处置服务。

首段成功时保留末行摘要。由获准流程结束原服务并以同一路径重启一次，等就绪后，将本案摘要原样作为第三参。下例对应美股手动案。

```sh
node personal/browser.mjs US-S STOP "$STOP_DIGEST"
```

重启段不发控制，只允许末尾新增一条 RECONCILED。剔除该条后全快照须与停机时同摘要，含原订单、成交号、标价序列、指标及资金。此对照不证明断电持久性。拒绝重启后再次下单的 HTTP 反例由后端专项另核。

## 股票离线回测

沿用上文页面前置。配套 Alpha `33acb3ce` 和 Relay `531e637c`。在同一工作台点「离线回测」，分别输入美股和港股股数与涨幅阈值，点「运行回测」。仅向同源 `POST /api/backtest` 发送 US-S 和 HK-S 各自的 `qty` 与 `min_move_bps`。港股按 100 股递增。每市仅一个合成日，估算买卖与模拟成交分开，不接卖单或账户。模拟工作台原有轮询继续。

结果按 USD、HKD 分列，净收益已含费用。胜率仅计完整平仓的样本。修改参数或再次提交立即清除上次结果。失败、配置回显不符、缺市或币种错配时两行一起撤下。换语不重复提交。

以下命令在 `apps/web` 执行。浏览器案单独使用已就绪的完整页面服务，模拟保持暂停。

```sh
node --test personal/state.test.mjs personal/backtest.test.mjs
node personal/browser.mjs BACKTEST
```

320 像素双语对照先核默认 10 股和 100 股，再将美股改为 1 股，预期净亏 0.04 USD、已平仓一笔、胜率 0.00%。两市阈值均改为 102 基点时，预期零笔、胜率留空。港股输入 99 股时禁提交。核三次回测请求、零控制请求和前后模拟快照一致。数据库隔离另由后端实测。回退时先撤界面提交，再撤服务接线。
