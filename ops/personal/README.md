# 个人模拟工作台离线入口

仅在核权和本版材料独核通过后使用。各段均在指定断网容器内以同一非 root 用户从只读挂载的 `/src` 执行。沿用[隔离检查](../simulator/isolation.sh)，只读根、无能力、禁止提权，仅回环，不发布端口。由外层提供 `MODE=SIMULATOR ACCOUNT_ID=A LIVE_ENABLED=false ALLOW_OPTIONS=false`，不挂凭证或宿主服务。脚本不创建容器、不安装依赖。

## 构建页面

按 [Web 锁](../../apps/web/package-lock.json) 预置只读 `apps/web/node_modules`（含 Linux x64 esbuild），独立挂载可写 `/out`，不挂数据目录。

```sh
sh ops/personal/offline.sh build
```

只新建 `/out/dist`，已存在即停。仅在成功退出后将同版完整目录（`index.html`、`app.js`、`app.css`）只读投送到运行副本的 `/src/apps/web/personal/dist`。在封存副本前预留挂载点。缺件或失败时保留现场，勿投送半成品。

## 前台启动与同库重开

两种启动方式均由外层核定并只读投送同版 Python 环境。用 `PATH` 选定解释器，若用 `PYTHONPATH`，只列已核只读依赖目录。不要依赖用户站点。启动时不下载、不安装、不预载 bt。

- 基础工作台使用 Python 3.11+、SQLite、时区数据及[基础依赖](../../tests/data/requirements.txt)中适配该解释器的已核材料。缺 bt 仍可读状态和急停。
- 普通股票回测另需[候选锁](../../backend/backtest/requirements.txt)的 24 项，限 CPython 3.12、Linux x86_64、glibc ≥2.27。两锁共用同摘要的 `packaging==24.2`，只投送一份。须先通过[独立审查与授权](../../backend/backtest/offline.md)，当前隔离批次禁用。

每个市场、每案独占持久可写的 `/work`，不得与源码或产物共用，禁止并发或中途换件。另挂容器专用可写 tmpfs 到 `/tmp`，禁止别名和嵌套挂载。脚本在开库前用 `mktemp -d` 新建私有目录（0700），强制 `MPLBACKEND=Agg`，将 `MPLCONFIGDIR`、XDG 缓存与配置、HOME 和 TMPDIR 限定在本次目录。挂载不符或创建失败即停。重开不沿用缓存。以下命令择一执行。

```sh
sh ops/personal/offline.sh start-new       # --db-mode new，仅首次，/work 必须为空
sh ops/personal/offline.sh start-existing  # --db-mode existing，原进程退出后重开本案原库
```

脚本将上方对应的模式参数追加到前台命令 `python -B -m backend.personal --db /work/demo.sqlite3`。即使预检后文件状态变化，`new` 遇已有库也拒绝写入，`existing` 缺库也拒绝创建。缺件、模式不兼容或对账失败即停，不省略模式重试，也不换库。

外层须核对同版投送、原进程退出及原库身份，并持续独占目录。脚本用 `exec` 交给前台 Python，信号直达服务。等服务打印 `SIMULATOR/A  http://127.0.0.1:8765/` 后，仅在同一网络命名空间访问该地址。

关闭页面不会停止模拟。先确认暂停或急停，再由获准流程结束服务，保全整个数据目录和日志。确认末个子进程退出后由外层随容器回收临时盘。回退只撤入口改动，禁止用旧版写含卖出的库。详见[服务约定](../../backend/personal/README.md)。

## 隔离实页

在上述断网容器创建前，将已核 B2 的 Node 放到 `$RT/bin/node`，Chrome 解到 `$RT/chrome-headless-shell-linux64`，系统依赖解到 `$RT/libroot`。沿用只读 Web 依赖（含 playwright-core），保留脚本执行位。在外层 Docker 参数中加入以下四项，`RT` 为本次独占投送目录的绝对路径。

```sh
--mount "type=bind,src=$RT,dst=/rt,readonly" \
--mount "type=bind,src=$RT/libroot/etc/fonts,dst=/etc/fonts,readonly" \
--mount "type=bind,src=$RT/libroot/usr/share/fontconfig,dst=/usr/share/fontconfig,readonly" \
--mount "type=bind,src=$RT/libroot/usr/share/fonts,dst=/usr/share/fonts,readonly"
```

美股示例用独占空库。按上文 `start-new`，等服务就绪后在同一容器的 `/src` 限时执行一次。

```sh
timeout -k 4 115 sh ops/personal/offline.sh browser US-S EXIT
```

入口核只读挂载、同源 Fontconfig 配置及引用、B2 Liberation 12 件摘要，再原样传参给 `personal/browser.mjs`。Chrome 解析规则只豁免 `127.0.0.1`，仍须禁网。缺件或超时立即停步，保全日志并按上文回收。勿借宿主字体。挂载通过不证明中文选面或实际字形。

### 中文导航（须另获本版批准）

普通 `browser` 保持纯 B2，缺少中文字形。中文导航用另一份干净 B2 副本。本版获批并经独立材料匹配后，由外层将 Debian `fonts-noto-cjk 1:20240730+repack1-1` 原包的数据按原路径解到该副本的 `$RT/libroot`，保留配置链接。沿用上方四处只读挂载和同版只读 dist，禁止宿主字体和旧缓存。

在两个终端依次执行，均从容器内 `/src` 启动。按上文先独立构建和投送页面。

```sh
# 首次使用独占空库，服务留在前台
sh ops/personal/offline.sh start-new
# 等待回环服务就绪后，在同一容器的另一终端执行
timeout -k 4 115 sh ops/personal/offline.sh browser-cjk NAVIGATION
```

普通导航无需挂载 `/out`。两种导航都禁用预载，须移除 `NODE_OPTIONS` 和 `NODE_PATH`。入口核 12 TTF、4 TTC、主配置、21 条规则及三件页面产物，错版即停，不回退。页面变更后须重核产物摘要。

仅在本版获准采图时，外层另建本次独占的可写空目录（运行用户所有、0700），从创建到封存禁止换件或并发写入。用其绝对路径增加 `--mount "type=bind,src=$OUT,dst=/out"`，与源码、构建输出、库及其他挂载分离，禁止别名和嵌套。不要预建 `/out/nav`。服务就绪后用下行替代普通导航命令，其他路径或附加参数均拒绝。

```sh
timeout -k 4 115 sh ops/personal/offline.sh browser-cjk NAVIGATION --screenshots /out/nav
```

驱动新建 `nav`，主动切换中英文，每语各取 1280 宽一张和 320 宽菜单收合、展开各一张。六图仅供双语两宽目检，不能证明默认语言、刷新保留或实际字体选面。首错即停，保留已有图片和日志。按上文停止服务，待全树退出后核对文件及摘要，封存后按容器 ID 和项目标签核空，仅回收本次临时目录，勿清空原库或复用证据目录。

## 获准后分项复核（NOT RUN）

仅基础环境、无 bt，独占空 `/work`、`/tmp` 临时盘和回环 8765，投送上述三件页面产物。在 `/src` 点名运行下列用例。用例自行串行启动两代前台服务，须允许父进程读取本案子进程的参数和缓存设置。

```sh
python -B -m pytest -x -q -p no:cacheprovider tests/personal/check_offline_start.py::test_base_desk_without_bt
```

核新建与同库重开的缓存各自私有、信号退出和手动急停恢复。合法双市请求在缺引擎时须整批返回 `503 BACKTEST_ENGINE_UNAVAILABLE`，不带单市或旧结果，不回退。运行中或状态未证也可能返回同码。另用缺少独立 `/tmp` 的副本核启动在开库前拒绝，空目录不得出现新库。

引擎另获准后再复用 [HTTP 专项](../../tests/personal/test_http.py) 的 `test_http_offline_backtest_engine_missing`（先成功再模拟缺件）及[页面 BACKTEST 对照](../../apps/web/personal/README.md#股票离线回测)（拦截 503 后双市清旧，不自动重试）。两项均不能替代无 bt 基础环境实测。
