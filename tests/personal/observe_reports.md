# 同次实页与模拟原账核对

仅在本版获准、同版材料和独立监护均就绪后使用。按 `ops/personal/README.md` 在指定断网环境以 `start-new` 新建一次，保持完整服务初始暂停。外层须核实服务独占原库 `/work/demo.sqlite3`、同一挂载与网络命名空间、页面版本和 `CHROME_PATH`。观察器不启动或关闭服务，不另发 HTTP 请求。

从只读 `/src` 执行下列命令，**替代**单独执行 `node personal/browser.mjs BROKER_REPORTS`。不与合成拦截案共用现场。

```sh
PYTHONPATH=/src python -B tests/personal/observe_reports.py
```

默认不采图。仅另获准采图时，在同一条命令末尾加 `--screenshots "${REPORT_DIR:?}"`，指定源码和数据目录外、父目录已核且尚不存在的绝对目录。原脚本独占写入八张回报区图。失败保留现场，不重跑补图。

## 判读

保存退出码、标准输出 JSON、标准错误和原服务日志。观察器先核原始暂停记录、双币开账、空流水和账头。前读结束后释放读事务，保留同一 SQLite 只读连接。仅调用一次原浏览器脚本，退出后另起快照，无论脚本是否成功均尝试复比。

- `browser` 仅在进程退出 0 且唯一输出为原服务完成标记时通过。非零退出为 FAIL，未启动或缺标记不作通过。原脚本在写图后还有末轮断言，图数不能代证通过。
- `rows` 分表比较 `demo` 原件和封印、`core_book` 期初和账头、`core_journal` 全部原流水。`commits` 比较同一连接的 `before` 和 `after` 两次 `PRAGMA data_version`。任一变化都判 FAIL，即使提交后恢复了原值。
- `identity` 核对文件设备号和 inode。缺库、非初始暂停或基线不完整时不启动浏览器。缺证见 `errors`，无已证失败时判 BLOCKED。总判定 `verdict` 对应退出码 0 PASS、1 FAIL、2 BLOCKED。缺失最终报告也不能判通过。

观察范围限本次窗口内的原库提交与原账。无法独证服务实际绑定的文件、采样间换库换回、已回滚写入或零发送。原服务页面检查非 GET 请求，未在发送前拦截。

判级专项另在获准的临时库运行，替代浏览器进程，仅核观察器。API 专项仍独立，不代替本次实页。

```sh
python -B -m pytest -q -p no:cacheprovider tests/personal/test_observe_reports.py
```
