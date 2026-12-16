"""Check the installed copies used by a parent and a sys.executable child."""
import importlib
from importlib.metadata import version
from pathlib import Path
import subprocess
import sys

expected = {
    "pytest": "8.3.5", "iniconfig": "2.1.0", "packaging": "24.2", "pluggy": "1.5.0",
    "jsonschema": "4.10.3", "attrs": "23.2.0", "pyrsistent": "0.20.0",
    "idna": "3.6", "jsonpointer": "2.0",
}
if sys.prefix == sys.base_prefix or sys.version_info[:3] != (3, 12, 3):
    raise RuntimeError("expected an isolated CPython 3.12.3 environment")
for name in [*expected, "pvectorc"]:
    path = Path(importlib.import_module(name).__file__).resolve()
    relative = path.relative_to(sys.prefix)
    if name in expected and version(name) != expected[name]:
        raise RuntimeError(f"unexpected {name} version")
    print("parent" if len(sys.argv) == 1 else "child", name, expected.get(name, "native"),
          relative, flush=True)
if len(sys.argv) == 1:
    subprocess.run([sys.executable, __file__, "child"], check=True)
