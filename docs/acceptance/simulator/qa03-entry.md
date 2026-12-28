# S03、S04 同键请求与原 E1

**草稿禁合，BLOCKED / NOT RUN。** [原表](README.md)和[合成输入](../../../tests/acceptance/simulator/synthetic-inputs.json)保持不变。两个入口分别从独占新库起步，按 #53 的 `CHECKSUM` 验输入。只限 SIMULATOR/A，live_enabled 和 allow_options 都为 false。

## 固定组合与节点

基于 #53 `4bd1e0118580c76489daeb0868f79720fdc40fbe`（含 #51 `bcd82654f1f660666d06542ab38be707ad0f7076`）。另各取一次 #50 `ec9b96bcabc406579021a0843fc6a8e85bd22550`、#52 `527dce269d8a66cb165ede10485a19e2b3ab6519` 相对 `5ce5ace0` 的增量。加入本次四件前的组合树应为 `0eb3587d45086edc12d5aac8caa810a215d3453a`。单独检出本分支缺持久源和 T4 依赖。

沿用[原隔离和留证条件](qa03-v1.md)。指定机断网 Docker、离线依赖、独立全程监护和原前置齐备后，才可在容器内分别点名。每条命令使用全新数据库和临时目录，禁止复用 data01。保存唯一选中节点、全部原始输出、退出码及独立进程清单。

```sh
python -m pytest tests/acceptance/simulator/qa03_s03.py::test_s03_concurrent_same_intent -vv -s -rs -p no:cacheprovider
python -m pytest tests/acceptance/simulator/qa03_s04.py::test_s04_same_key_quantity_conflict -vv -s -rs -p no:cacheprovider
```

## 写入前的判据

- S03 在两条物理连接就绪后，用双线程屏障同时放行两次相同原文的 T1。账户锁决定进入次序。分别记录线程、后端、完整事务号、锁内 K/I 两读、决定和结果。胜方写 DATA、原件、绑定、预留及 T1 审计。败方须读到胜方的同一行和原决定，命中 REPLAY，不得获得新决定、签发或预留。验完退出只读分支，回滚该锁事务以免追加 T1 审计。任何其他异常直接失败。
- 双方退出后，第三连接独读唯一 T1 审计、收单和三行 OMS 事实，逐行比胜方事务号低 32 位。只有一份 10000 分预留，未交 RECEIVE。再回到原胜方线程及连接，领取唯一待发并进入原 T2、CALL。屏障证明入口同时放行，调度顺序不限。单个实验内的线程和事务记录不证明跨入口互斥或外部独立授权。
- S04 从原 10 股已接受且映射 OPEN 起步。仅改数量为 11 并重算 intent_hash，保持事件、K、I、原信号及授权。先核 v1 结构与摘要，账户锁内分别按 K、I 找到原文和 T1 行版本，要求 RISK 与 DATA 重放均拒 INTENT_CONFLICT。损坏摘要、提前拒绝或 REPLAY 都失败。锁内及退出后逐行复比含 xmin 的收单、事件键、送达、OMS 控制、事实及审计。按原水位再读源端，原单和回调不变，仍留 100 USD。截面比对不代证未留痕的短暂变动。

## 两案各投一次

`qa03_entry.py` 复用原 `dispatch`、`open_book` 和 `deliver`。原 E1 只撮合一次。结算进程退出后按独留游标读回，网关退出后再核原引用、末水位与七流。预期 C 取写者计数 1，S 取持久 OUTCOME 1，L 独数 t4_batch 为 1。另核 OMS 原预留耗用一次、另释零次，现金 900 USD、10 股、预留 0。

缺证停步，提交不明仅只读查证，禁止补号、重发、重撮或重结。消费 ACK 不在此增量内。O5 尝试数与成功数缺证分别记 UNKNOWN，历史 FAIL 保留。撤回时先停用两节点并保全水位、游标、原账和未决预留，另审撤回四件，不重跑原库。
