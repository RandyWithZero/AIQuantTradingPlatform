# 美港期权只读回放

在已获准且独立监护就绪的指定断网 Docker 容器内，从只读仓库根目录执行。使用项目现有数据测试环境（含 jsonschema、psycopg 和时区数据），`/tmp` 为可写临时盘。命令无需数据库服务。

```sh
python -B -m tools.option_replay
python -B -m tools.option_replay --json
```

两种输出均按 US-C、US-P、HK-C、HK-P 分列 26 步合成历史。现金用本币整数分，各合约独立起算，不能跨币种相加。事件张数与剩余张数分列，乘数用于权利金，每张交割股数取自交割物。JSON 另含 UTC 时刻、执行价、到期和交割条款。

**读表例子**　US-P 乘数 37，每张交割 75 股。按固定样例，US-P/4 指派两张后为 133875 美分、150 股。US-P/5 的 `target` 指向 US-P/4，冲回至 313875 美分、0 股，保留初始权利金。原行的 `reversed_by` 指回 US-P/5。US-P/6 为新指派一张。CANCEL 仅撤销待确认记录。

仅使用[四合约固定原件](../../backend/options/lifecycle/README.md)和 SIMULATOR/A，保持 `live_enabled=false`、`allow_options=false`。每次在临时目录新建隔离 SQLite 页游标，复用 OMS 去重与 Core `trial_prefix` 逐行复算，不读写交易账。重复原件不双计。缺步、错序或冲突时非零退出，标准错误给出原因，标准输出不发部分结果。无交易入口，不评价策略收益或交易可用性。

## 专项验证

```sh
python -B -m pytest -q -rs -p no:cacheprovider tools/option_replay/tests/test_option_report.py
python -B -m pytest -q -rs -p no:cacheprovider tools/option_replay/tests/test_option_report_ledger.py
```

第一项对照 QA-02 的 `vega.tsv`，覆盖显示、重复、漏步和错绑。第二项另需已批准的 QA-02 隔离合成 PostgreSQL 环境，复用已入账的双币股票样例，比较回放前后账务、写入计数、授权、订单和网关观测。跳过不计通过。回退先停用命令，保留原件，撤回本目录增量。
