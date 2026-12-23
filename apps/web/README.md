# WEB-01 合成账户只读样例

入口为 `src/sample.jsx`。只显示 SIMULATOR/A、LOCAL_SIM，两个交易开关均关闭。页面不请求账户、不存储余额、不加载测试入口。没有交易、撤销、启停或切换环境的控件。四行只展示已知状态，缺失报价不填零。通用 SYNTH 按股计，不能分配给任何市场。

## 账户 GET 对照

`tests/get-ae9475c.json` 来自提交 `ae9475cfb02b21d5afa326b3555a07725df1c19c` 的 15 例进程内合成 GET。按用例 ID 保留请求的路径、方法、合成会话类别和实测响应的状态码、缓存头、正文。两次独立取证的上述投影一致。此文件的 SHA-256 为 `def17fb7b274ef66d91871ce7992c04440a71a3b7227cee2f43712bdf9811d59`。历史 403/503 缺少 Cache-Control，保留原值 null。单测另构造错误响应带 no-store 的对照，不作为服务端修复证据。

|用例|页面断言，仅测试入口使用独立合成证明|
|---|---|
|Z1、Z2|区分余额、预留、可用。全额预留时可用 0.00，0 股、0 批。成交后 10 股、2 批，三项美元金额均为 0.00。HKD 0.00 保留。|
|Z3|HKD 缺键显示 Not provided，不能沿用上次余额。六个成功响应的汇率时点与总值均为 null，不折算。|
|P1、P2|VIEWER 与 AUDITOR 的合成读权均只限 account:read。4 股、1 批，USD 960.00 = 预留 60.00 + 可用 900.00。|
|H2|200 PARTIAL，明确警示 NEEDS_REVIEW，保留原账与预留。不推断冲正、释放或停机。|
|F1–F7、H3|拒绝读时立即移除账户区、旧警示及数值。H3 无权且缺历史，仍只显示拒读。|
|H1|有读权但缺历史，503 HOLD 清空账户，显示读取失败。旧 200、迟到回调、重复回调不能恢复。|

`backend/core/api.py` 和 `backend/core/ledger.py` 是 v1 的字段来源。没有可离线生成的账户 OpenAPI，`src/status.ts` 仅校验此合成投影，按整数分核对原币金额。缺必需字段、错域、错版本和无读权时拒显。未提供的订单阶段、风险、停机状态、权限有效期均为未知。响应缺逐市场字段、可信源时点、请求绑定和连续水位，不能据此开放正式读取。

|市场行|币种及单位|行情|联验|功能|
|---|---|---|---|---|
|US stocks|USD · shares|Missing|Not run|Not connected|
|US options|USD · contracts|Missing|Not run|Disabled|
|HK stocks|HKD · shares|Missing|Not run|Not connected|
|HK options|HKD · contracts|Missing|Not run|Disabled|

`tests/account-cases.mjs` 只将响应交给测试用读取器。测试上下文独立给出角色和权限，不从 HTTP 200 或缓存头推导。账户成功展示仅由隔离测试中的合成证明驱动。测试入口同时保留旧的纯展示用例，不能在样例中注入读数据。

## 断流、拒读与恢复

`src/page.ts` 在开始读取时清空上一份显示，断流、拒读、撤权、离页、后台、冻结及历史恢复均废止在途回调。每次回调只可消费一次。回到前台、旧授权标签、重复 200 或批次增加均不能恢复权限。静态样例未配置证明来源，始终隐藏账户区。

`tests/recovery-fixture.mjs` 独立模拟同域主体、会话代次、读权、请求绑定、完整响应、UTC 毫秒和连续水位。源时点必须严格推进且处于本次读取开始到当前的闭区间，授权和快照到期等号均失效。失败不能推进水位。`tests/pages.jsx` 分页记录合成 React 输出，覆盖乙页未见 42 后独立读 43、旧代迟到、历史页恢复与通知迟到。若断档后旧帧仍可见即失败，只见事后空图则缺证。DOM 检查无法证明物理首帧或清屏上界。

### 浏览器逐例对照与到期清屏

在同一 `accountPage` 与 `bindPage` 路径，F1–F7、H3 的 403 和 H1 的 503 各跑两种输入。original 保留缺头，pr26 仅把缓存头改为 no-store。每项独立打开合成页，先确认 H2 含值及警告，新读立即清空，保留未交付的 P1 回调。用新证明重新显示 H2，直接提交错误后检查账户区、警告和旧文字均消失。迟到的 P1 回调连续两次不得重绘，无证明重读保持隐藏。这 18 项只查展示，不验证实际浏览器缓存。

只有独立证明同时给出有效截止和可信清屏耗时上界，且剩余时间严格大于上界时，才在显示前安排撤下。取原授权、当前授权、快照期限中最早者，扣除上界后触发。缺界、超时或无法安排清屏一律拒显。新读和生命周期清空都会取消旧计时，过期回调不能撤下更新的快照。静态样例没有此证明源。

`tests/lifecycle-browser.mjs` 用同一含值页模拟后台、冻结、历史恢复、授权到期、快照到期和迟到通知。合成上界 100 ms 仅供构造正例。分别记录最后含值和首次空白的动画回调、恢复同步输出及恢复后首个动画回调。恢复必须空白，换代不能替代新读。后台事件为合成输入，回调只采样 DOM，无法证明真实合成帧、后台调度或首帧时限。保留双页反例，缺少逐页物理时限证据仍阻断正式展示。

## 获准后的隔离验证

本目录的声明与锁须与获批原件逐字节相同。仅限指定节点、Linux x64 glibc、断网只读 Docker、非 root、禁止提权、无 capabilities，SIMULATOR/A、LIVE_ENABLED=false、ALLOW_OPTIONS=false。先由独立管理员核验整批授权与物料。只有同批真实 `check-kit.sh` 返回 `MATERIAL_MATCH` 且退出 0 后，才可执行以下步骤。脚本无法自行证明授权。变更物料须重审。

1. 只读挂载 `ops/simulator/isolation.sh` 到 `/check.sh` 及管理员原始校验日志。WEB01_CHECK_LOG 引用该日志，WEB01_CHECK_EXIT 取实际退出码。在全新 tmpfs 复制本目录，排除 node_modules、dist。使用本批 Node 24.15.0、独立 npm 11.16.0 和预置的离线缓存。核对工程声明、锁和隔离脚本的摘要，见 `scripts/offline.sh`。
2. 在该工作副本按下列顺序执行，保留命令、退出码、首错与脱敏日志。失败即停。浏览器阶段由隔离环境负责人同步监测空白页、样例及全进程树，分别保留原始观测。CHROME_PATH、CHROME_LIBS 指向本批浏览器和运行库，OUTPUT 指向证据目录。

```sh
npm ci --offline --ignore-scripts --include=dev --include=optional --no-audit --no-fund
sh scripts/offline.sh build
sh scripts/offline.sh unit
sh scripts/offline.sh browser
```

|阶段|判据|
|---|---|
|build|tsc 检查后 Vite 分别构建 dist/vite/sample 和 dist/vite/harness，保留 CSP，各自只加载本地 CSS 和单一脚本。样例不得包含测试模块。使用本入口替代历史 npm run build 的 esbuild 页面打包。|
|unit|Node 单测含 account.test.mjs。仅为页面静态输出检查使用 esbuild 打包 tests/pages.jsx。|
|browser|核对构建摘要后只用 status-vite 产物。1280、360、320 三档检查市场行、窄屏溢出及无写控件。S15 四轮分别轮换 4999 ms、5000 ms、未来 1 ms、缺时。account-browser.mjs 核对 GET 夹具、清空与拒显。页面请求与进程树分开取证。|

静态样例、夹具、实际浏览器、全进程树和服务联调分别记录。既有进程树零外联尝试失败仍须独立复核。无同版证明不得启用正式读取。回退时停用样例并保留证据，已合入时通过独立评审的回退 PR 处理。
