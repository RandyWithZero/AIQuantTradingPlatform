# 本地模拟绑定

Linux 单用户串行调用。调用方须独占可信目录，以下示例只在临时目录演示。沿用合成回报的依赖和来源白名单，来源可换成 TIGER。只从本次返回的选项选户。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from backend.personal.binding_settings import BindingSettings
from backend.simulator.markets.evidence import Config

config = Config("SIMULATOR", "A", False, False, "US-S")
with TemporaryDirectory() as directory:
    path = Path(directory) / "choice.json"
    settings = BindingSettings(path, config)
    source = "IBKR"
    flow = settings.verified().apply(dict(action="authorize", source=source))
    option = flow["choices"][0]["option_id"]
    selected = settings.verified().apply(dict(action="select", source=source,
        flow_id=flow["flow_id"], option_id=option))
    bound = settings.verified().apply(dict(action="confirm", source=source,
        flow_id=selected["flow_id"], option_id=option))
    assert bound["state"] == "SIMULATED" and bound["saved"]
    assert settings.verified().status() == bound
    settings.verified().apply(dict(action="unlink", source=source, binding_id=bound["binding_id"]))
```

每次读写前调用 verified()。重启时用同一路径和受信配置重新构造，重新读取 binding_id。只保存 version、source、option_id。授权仅在内存有效，120 秒到期，取消用 cancel、source 和当前 flow_id。存储失证时停止使用原实例，核实文件后重新读取，禁止自动重试。停用期间有效文件整份替换或删除无法辨别。

仅提供离线模拟选择，无真实授权、交易、引擎或 HTTP 入口。ADR 0007 的服务接线、请求回执与双语页面属于联合版。
