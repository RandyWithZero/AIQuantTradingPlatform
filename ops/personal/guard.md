# 前端单测监护候选

**维持阻断，仅供同版复核。** 心跳检测有空窗，双方均停调度时无法独立强制停止目标树。此次开发没有运行许可。目标仅限 Console 首次在 `/src/apps/web` 执行
`node --test personal/state.test.mjs`，版本 `d79dcdad987a3dbf14c2ae6deff80efe5944dc60`。
不可替换成当前分支、后端或 Audit 的独测。截止 2027-01-01 04:00 UTC，失效即停，不重试。

## 启动前交接

1. 获准后由 Ops 独立核实本次两方真实平台记录、目标和允许操作、剩余次数、无并发、指定机 VM-0-2-ubuntu 的本机 Docker default 端点和服务端、原批准镜像摘要对应的本地 Image ID 及原材料。两份任务号只作索引。Ops 独占容器外的证据目录，执行方不得读取配对值、代答或修改日志。缺少这些条件不启动。
2. Ops 拟在复核过的组件版本根目录执行 `python3 -B ops/personal/observe_guard.py pair "$NEW_PRIVATE_DIR"`。只给 Console 输出的摘要。配对值仅用于当次通道，摘要本身不能作为就绪凭据。
3. 由 Console 用原获准条件准备只运行监护入口的实例。Linux amd64、非 root、私有 PID 命名空间、只读根、无网络、无能力、no-new-privileges，禁用自动删除、重启、TTY、健康检查、额外 init 和端口。保留 stdin，默认短 ID 主机名。只读绑定封存原版到 `/src`（web 子树无附加文件），同版 `ops/personal/guard.py` 到 `/guard.py`。工作目录同目标。传入 `MODE=SIMULATOR ACCOUNT_ID=A LIVE_ENABLED=false ALLOW_OPTIONS=false` 及 `PAIR_SHA256`。唯一 PID 1 入口为 `/usr/bin/python3 -I -S -B /guard.py`。镜像必须已有 Python 3.11+ 标准库、隔离自检所需工具及 Node。原镜像或内核不支持时停止，不安装、不加权、不改宿主或隔离策略。
4. Console 交完整实例 ID。Ops 核对封存输入和实际实例，前台保持 `python3 -B ops/personal/observe_guard.py watch "$NEW_PRIVATE_DIR" "$CID" "$IMAGE_ID" "$CONSOLE_RUN" "$OPS_RUN"`。PID 1 在 90 秒内等候配对，校验 web Git 树，只有停在 exec 前且已设置跟踪的子进程才可报 armed。Ops 核 ID、组件摘要、版本、目录、命令和双方绑定，将 bind、armed、ready 及后续事件逐条写入独占的 `events.jsonl`，fsync 后回应。须以独立方当次真实日志确认已接管，禁用模拟记录。
5. Ops 在 ready 后必须先收到首个 pulse，持久化并写出应答后才提示等待 Console 放行。门控须按时收到并核验该应答，提前信号或遗留唤醒字节均导致停步。应答写出与门控确认之间若收到信号也停步，不补发。仅 Console 在核实接管、首拍及前置后，对同一实例发一次 `docker --context default kill --signal=USR1 "$CID"`。信号发送方仍由外层核实。启动交接总限 120 秒。release 须独立落盘应答，完整收答及放行前均核对发出挑战时确定的同一截止点，后续心跳不得延期。未接管不发信号。不得重启、另起 exec、另附着写入或并行跑其他任务。

## 停步与证据边界

- 只跟踪自己直接创建的子进程及内核 fork、vfork、clone 通知的后代。仅支持原生 x86-64 syscall 信息。子树附加收紧过滤，将 clone3 置为不可用以使用可检查的 clone 参数。拒绝脱离跟踪、异步 io_uring 和不支持的 ABI。目标不继承监护标准流、配对值或网络描述符。仅放行本地 AF_UNIX socketpair，socket、连接、发送、监听等入口保守判停，可能包括本地 IPC。记录调用名与 TID，无法据此推断远端地址或实际传输。
- 目标输出以 base64 分块原样保存，仅在独立受控目录内核对，外发须脱敏。首个可见失败、禁止调用或非零退出即停止子树。父先退出仍追踪余下子进程。正常结束需要内核无子进程、两方活跃集合均空、退出记录齐备和同实例正常结束。监护结束码不能替代核对测试总数、全过、零跳过、外联尝试及隔离证据。
- 门控检测到失联即停，PID 1 退出由 EXITKILL 和私有命名空间兜底。心跳间隔最多 250 ms，应答期限 1 秒。Ops 端独立等首条记录最多 5 秒，此后等完整记录最多 1.5 秒。超时、提前 EOF、短帧、断管、记录异常等均须重新核实完整 ID、首次启动时间和零重启，只对仍在运行的原实例发 KILL。需事先核实 Ops 已有当次定向停步权限，缺权不得开测，禁止增权。检查和停步分两次调用，仍须外层保证独占、不重启。
- 排空失败也先采集容器 wait 和同实例退出状态，再报失败。wait 缺证保留可核实的 inspect 终态，不能据此判成功。断流后尽力保留同实例终态和原错，末子退出和外联计数均记 UNKNOWN。日志介质失效时不保证可落盘。调度、截止检查至放行和 Docker 响应均有时间差，双端同时冻结缺少独立强制停树机制。
- 拟单独复核 `python3 -B -m pytest -q tests/personal/test_guard.py`。合成输入覆盖原放行期限、首拍确认前信号、跳过首拍、父先退和实际 watch 调用链。正常排空且容器退出 0 时，单独缺 wait 或单独 attach 非零各自判失败。时钟、管道、Docker 及同步操作使用替身，不能验证真实接管、内核支持或进程清理。回退时停用该入口，逆序撤回组件变更，原单测仍须具备获准的独立监护。
