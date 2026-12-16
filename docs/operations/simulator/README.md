# 离线模拟测试环境

从仓库根目录运行 `ops/simulator/run.sh`。每次调用新建一个隔离项目，结束即销毁。仅用于已审核的合成输入和测试代码。环境自检不代表迁移、订单恢复或产品验收通过。

## 准备与自检

在项目指定的 Linux x86_64 测试机核对运行时、主机与本机 Docker 服务端。将内部批准的主机名写入当前终端的 `EXPECTED_HOST`，不要从当前 hostname 自动赋值。使用 Bash、Git、GNU tar、Docker Engine 和系统级 Compose v2 插件。验证环境使用 Engine 27.5.1 和 Compose 2.32.4。清除 Docker 远端覆盖，保持 default 上下文和本地 Unix 套接字。镜像必须已按 `compose.yaml` 中的完整摘要预置，不在线拉取。

```bash
: "${EXPECTED_HOST:?请填写已批准的节点名}"
export EXPECTED_HOST
docker context show
docker context inspect default --format '{{.Endpoints.docker.Host}}'
docker --context default info --format '{{.Name}} {{.ServerVersion}}'
docker --context default image inspect $(awk '/image:/ {print $2}' ops/simulator/compose.yaml) --format '{{.Id}} {{json .RepoDigests}}'
run=ops/simulator/run.sh
"$run" config
OPS_SYNTHETIC_CANARY=synthetic "$run" selftest
```

`config` 使用空环境文件、独立项目名和显式配置执行 `docker --context default compose --env-file /dev/null -f ops/simulator/compose.yaml -p <project> config -q`。自检无需 wheel 或业务文件。它用 `up --wait --pull never` 启动 PostgreSQL 16，检查两个容器的隔离和套接字，验证测试身份不能以 postgres 登录。在新连接确认提交的 1 存在且回滚的 2 不存在。仅导出合成 probe schema，销毁并重建实例，先确认旧 schema 不存在，再恢复并核对只剩 1。两次启动均检查交易开关。成功返回 0。

## 运行已批准的测试

`contracts`、`data` 接收容器内的命令及参数。默认读取当前仓库 HEAD，或通过 `SOURCE_REV` 指定已在本仓库取得的完整提交 SHA。启动脚本和 Compose 来自当前检出，测试源码来自指定提交，分别记录两个版本。未提交的源码不会进入容器。请先核实选中的代码、测试数据及依赖锁均适合离线模拟。

- `WHEELS` 设为离线 wheel 目录的绝对路径。Python 3.12 只使用锁中 SHA-256 匹配的包，容器内 pip 使用 `--no-index --only-binary=:all: --require-hashes`。契约使用 PR #3 集成时的 `ops/simulator/contracts.lock`。DATA-01 直接使用所选提交的 `tests/data/requirements.txt`，需包含 psycopg 及其二进制包。
- `sql` 将标准输入交给受限用户的 `psql -X -v ON_ERROR_STOP=1 -f -`。每次调用是全新空库，因此 up 和 down 要放在同一次调用。仅输入已经审核过的合成 SQL。
- 下例先运行契约与失败探针。预期测试进程退出 37 时入口也退出 37。缺镜像或 wheel 时补齐指定摘要后重试，禁止切换远程目标或联网安装。

```bash
: "${WHEELS:?填写契约 wheel 目录}"
export WHEELS
"$run" contracts python -m pytest tests/contracts -q -p no:cacheprovider
rc=0
"$run" contracts python -c 'raise SystemExit(37)' || rc=$?
test "$rc" = 37
```

以下由 DATA-01 负责人在取得含迁移及测试的提交后执行。先按对应版本设置 `SOURCE_REV` 和 `WHEELS`。测试容器内已设置 `DATA01_OPS_TEST=1`，用例自行迁移。核对跳过数，数据库用例跳过时记录 NOT RUN。

```bash
set -euo pipefail
: "${SOURCE_REV:?填写 DATA-01 提交}" "${WHEELS:?填写 DATA-01 wheel 目录}"
export SOURCE_REV WHEELS
git show "$SOURCE_REV:db/migrations/001_simulator.up.sql" > /dev/null
git show "$SOURCE_REV:db/migrations/001_simulator.down.sql" > /dev/null
{
  git show "$SOURCE_REV:db/migrations/001_simulator.up.sql"
  echo
  git show "$SOURCE_REV:db/migrations/001_simulator.down.sql"
} | "$run" sql
"$run" data python -m pytest tests/data -q -rs -p no:cacheprovider
```

## 隔离和回退

| 身份 | 可见范围及出口 |
|---|---|
| 宿主编排 | 仅本机 default 的 `unix:///var/run/docker.sock`。独立临时目录，显式 Compose 文件，空 Docker 客户端目录。宿主不执行测试代码。 |
| PostgreSQL UID 70 | 只读根，数据在 tmpfs。管理员仅能从库容器以本地 postgres 身份通过 peer 初始化。无 TCP 监听或端口发布。 |
| SQL 客户端与 Python UID 1000 | 通过本项目专属 `/run/data01` 套接字、5432、本地信任规则访问同名库和角色 `data01_test`，仅授 CONNECT、CREATE 和 TEMP。Python 只读挂载套接字、筛选后的源码和 wheel，依赖安装在临时内存盘。 |
| Paper、实盘与生产 | 不配置身份、凭据、网关或出口。两个服务均为 network_mode none、无附加能力、禁止提升权限、无宿主 Docker 套接字，固定 SIMULATOR/A，LIVE_ENABLED=false，ALLOW_OPTIONS=false。 |

环境检查覆盖容器边界和合成标记，不读取生产秘密，也不验证生产权限策略。禁止将凭证放进命令参数、测试文件或日志。缺少授权节点、摘要不符或启动失败时停止，保留脱敏后的首轮输出、版本和退出码。

正常退出及可捕获的中断由入口按本次随机项目名执行 `down --volumes` 并清理临时目录。断电或强制终止后，按日志中的完整项目名核对容器与卷的 `com.docker.compose.project` 标签、工作目录和运行归属。仅对确认遗留的本次项目，用相同 Compose 文件、项目名和原临时目录作为 INPUT 执行 `down --volumes`，再移除对应临时目录。禁止全局清理。回退代码时停用入口，从最新 main 另开 revert PR，复核后合入。无需回退业务数据。
