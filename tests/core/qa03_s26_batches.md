## S26 原账批独读

在 #100 联合树上单叠本分支相对 #86 的差异。仅供双关、每例全新独占的合成库，父进程保有本次初态和锁内记录。沿用原隔离、监护和停点。**NOT RUN，禁合。**

### Relay 接点

在 `qa03_s26_csl.py` 中保留 #100 的绑定、源端检查及异常收集。实际变体登记、C/S 初读齐备后才开账表窗口。不要重复创建五表或用原合法 I 替换变体。调用片段按原有三个阶段分别放入，省略的检查和异常分支仍须保留。

```python
from tests.core.qa03_refusal import RefusalWindow

# INITIAL after source checks. ctx is the parent returned by prior._start.
window = RefusalWindow(db, original, origin, index, ctx, actor)
opening.read_batches(window, origin, 0)

# Inside the local attempt block, replace both original branches.
result, xid = window.attempt(origin, actor, locked_check=capture)
assert result == reason

# AFTER_ATTEMPT even on local or C/S evidence loss.
closing.read_batches(window, origin, 0 if acl else 1)
```

`index` 从 0 起。`origin` 保留实际待拒字节及初态四键。构造器只对基准 I 校验可受理性，再用 v2 变体和原上下文复比实际字节与操作。前六例仅调用一次原 `q.issue`，在同笔锁内调用可选只读 `capture(tx)`，Relay 可独立取 `workers._session(tx.db)` 和 `workers._xid(tx.db)`，并对照返回的 xid8。不可另发一次 T1，不可在此调用要求 T4 表及源目录不存在的 `recovery._empty`。第七例走 `local._policy`，调用 capture 零次，返回 `("FORBIDDEN", None)`。仅验证未登记操作的拒绝。

初末各新连只读可重复读。核原库与表身份，先数全表账批并保留原行，再查其余四表。修订 1 从原锁内 xid8 核提交，再核唯一 T1 审计、原控制行和报价 xmin，复算原指纹，要求无签发事实、预留或数据投递。修订 0 复比初始控制行及空审计、空报价。只在本次预期截面齐证且正常退出时提供 L=0。缺件或错绑时不给零。已证非空沿用 #100 捕获的 `S16_UNEXPECTED_LEDGER_ROWS` 和样本，日志名为 `S26_LEDGER`，后续失证保留 FAIL。辅助表正数不代填 L。

受信父进程负责实际入参、身份与锁内调用的对应。拒绝审计本身不存原字节或角色。仅限同次短时独占库，无跨 xid 回绕、共同回退或截面间瞬变保证。C/S、O5、现金和股数均不能由 L 推出。撤回先停用 Relay 接线，再逆撤本分支增量。无迁移，不删除原证。

### 精确节点

仅在前置另行核齐后，每次选一条 `python -m pytest 'tests/core/qa03_s26_batches.py::<节点>' -vv -s -rs -p no:cacheprovider`。以下是静态预期。

|节点|预期或首拒|
|---|---|
|test_s26_batches[version]|VERSION_UNSUPPORTED，0→1|
|test_s26_batches[currency]|CURRENCY_MISMATCH，0→1|
|test_s26_batches[precision]|SCHEMA_INVALID，0→1|
|test_s26_batches[unit]|UNIT_INVALID，0→1|
|test_s26_batches[research]|SCHEMA_INVALID，0→1|
|test_s26_batches[readonly-submit]|FORBIDDEN，0→1|
|test_s26_batches[readonly-policy]|FORBIDDEN，0→0|
|test_s26_before_setup[substitute-I]|S26_INPUT，建表前|
|test_s26_before_setup[wrong-actor]|S26_ACTOR，建表前|
|test_s26_same_reason_wrong_bytes|S16_LEDGER_ORIGIN，同因换件不计数|
|test_s26_no_attempt[missing-T1]|S26_NO_REFUSAL，空扫仍阻断|
|test_s26_no_attempt[missing-ACL]|S26_NO_REFUSAL，双零版不证明调用|
|test_s26_audit_ownership|已交异笔与错因拒于 S26_REFUSAL_AUDIT，缺号拒于 S05_MISSING_H1_XID，降版拒于 S26_EXPECTED_REVISION|
|test_s26_lost_evidence[absent]|缺表 BLOCKED|
|test_s26_lost_evidence[no-audit]|空扫缺审计 BLOCKED|
|test_s26_lost_evidence[batch-gap]|账批 1 后缺表 FAIL|
|test_s26_lost_evidence[batch-audit]|账批 2 后缺审计 FAIL|
|test_s26_lost_evidence[inbox-exit]|收件 1 后退出失证 FAIL|

末五项仅核分类，不作为实际观测。S16 复核沿用 `tests/core/qa03_s16.py` 原节点。
