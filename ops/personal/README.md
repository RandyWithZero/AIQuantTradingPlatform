# 个人模拟工作台离线入口

仅在本版获准、独立监护就绪后使用。两段均在指定断网容器内以同一非 root 用户从只读挂载的 `/src` 执行。沿用[隔离检查](../simulator/isolation.sh)，只读根、无能力、禁止提权，仅回环，不发布端口。由外层提供 `MODE=SIMULATOR ACCOUNT_ID=A LIVE_ENABLED=false ALLOW_OPTIONS=false`，不挂凭证或宿主服务。脚本不创建容器、不安装依赖。

## 构建页面

按 [Web 锁](../../apps/web/package-lock.json) 预置只读 `apps/web/node_modules`（含 Linux x64 esbuild），独立挂载可写 `/out`，不挂数据目录。

```sh
sh ops/personal/offline.sh build
```

只新建 `/out/dist`，已存在即停。仅在成功退出后将同版完整目录（`index.html`、`app.js`、`app.css`）只读投送到运行副本的 `/src/apps/web/personal/dist`。在封存副本前预留挂载点。缺件或失败时保留现场，勿投送半成品。

## 前台启动与同库重开

预置 Python 3.11+、SQLite、时区数据及[离线依赖](../../tests/data/requirements.txt)。每个市场、每案独占一个持久可写目录挂到 `/work`，不得与源码或产物共用，禁止并发或中途换件。以下命令择一执行。

```sh
sh ops/personal/offline.sh start-new       # --db-mode new，仅首次，/work 必须为空
sh ops/personal/offline.sh start-existing  # --db-mode existing，原进程退出后重开本案原库
```

脚本将上方对应的模式参数追加到前台命令 `python -B -m backend.personal --db /work/demo.sqlite3`。即使预检后文件状态变化，`new` 遇已有库也拒绝写入，`existing` 缺库也拒绝创建。缺件、模式不兼容或对账失败即停，不省略模式重试，也不换库。

外层须核对同版投送、原进程退出及原库身份，并持续独占目录。等服务打印 `SIMULATOR/A  http://127.0.0.1:8765/` 后，仅在同一网络命名空间访问该地址。

关闭页面不会停止模拟。先确认暂停或急停，再由获准流程结束服务，保全整个数据目录和日志。回退只撤入口，禁止用旧版写含卖出的库。详见[服务约定](../../backend/personal/README.md)。
