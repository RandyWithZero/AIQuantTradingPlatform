"""Opt-in only. Requires the isolated base image, mounted UI and a fresh /work."""
import os
import select
import signal
import subprocess
import sys
import time
from contextlib import closing, contextmanager
from http.client import HTTPConnection
from importlib.util import find_spec
from pathlib import Path
from stat import S_IMODE

from test_http import HOST, ORIGIN, PORT, backtest_config, exchange


DB = Path("/work/demo.sqlite3")


def check_process(pid, mode):
    proc = Path("/proc") / str(pid)
    assert (proc / "exe").samefile(sys.executable)
    assert (proc / "cmdline").read_bytes().split(b"\0")[1:] == [
        b"-B", b"-m", b"backend.personal", b"--db", bytes(DB), b"--db-mode", mode.encode(), b""]
    keys = {b"MPLBACKEND", b"MPLCONFIGDIR", b"XDG_CACHE_HOME", b"XDG_CONFIG_HOME", b"HOME", b"TMPDIR"}
    settings = dict(item.split(b"=", 1) for item in (proc / "environ").read_bytes().split(b"\0")
                    if item.partition(b"=")[0] in keys)
    assert settings[b"MPLBACKEND"] == b"Agg"
    root = Path(os.fsdecode(settings[b"TMPDIR"]))
    assert root.parent == Path("/tmp") and root.name.startswith("personal.")
    assert settings[b"HOME"] == bytes(root)
    for key, name in ((b"MPLCONFIGDIR", "mpl"), (b"XDG_CACHE_HOME", "cache"), (b"XDG_CONFIG_HOME", "config")):
        assert settings[key] == bytes(root / name)
    for folder in (root, root / "mpl", root / "cache", root / "config"):
        assert folder.resolve(strict=True) == folder and folder.is_dir()
        assert folder.stat().st_uid == os.getuid() and S_IMODE(folder.stat().st_mode) == 0o700
    assert root.stat().st_dev not in {DB.stat().st_dev, Path("/src").stat().st_dev}
    return root


@contextmanager
def foreground(mode):
    env = dict(os.environ, MPLBACKEND="TkAgg", MPLCONFIGDIR="/work", XDG_CACHE_HOME="/src",
               XDG_CONFIG_HOME="/work", HOME="/work", TMPDIR="/work")
    with subprocess.Popen(["sh", "ops/personal/offline.sh", "start-" + mode], cwd="/src", env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0) as child:
        try:
            deadline = time.monotonic() + 15
            output = b""
            while output.count(b"\n") < 2:
                left = deadline - time.monotonic()
                assert left > 0 and select.select([child.stdout], [], [], left)[0], "startup timed out"
                chunk = child.stdout.read(1024)
                assert chunk and len(output) + len(chunk) <= 2048
                output += chunk
            isolation, ready = output.splitlines()
            assert isolation.startswith(b"uid=") and ready == f"SIMULATOR/A  {ORIGIN}/".encode()
            assert child.poll() is None
            yield check_process(child.pid, mode)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise
        assert child.returncode == -signal.SIGTERM


def test_base_desk_without_bt():
    assert find_spec("bt") is None
    assert not any(DB.parent.iterdir())
    with foreground("new") as first:
        original = DB.stat()
        dist = Path("/src/apps/web/personal/dist")
        for path, name in (("/", "index.html"), ("/app.js", "app.js"), ("/app.css", "app.css")):
            with closing(HTTPConnection(HOST, PORT, timeout=5)) as client:
                client.request("GET", path)
                response = client.getresponse()
                assert response.status == 200 and response.read() == (dist / name).read_bytes()
        paused = exchange()
        assert paused["status"] == "PAUSED" and "stop" in paused["allowed_actions"]
        assert paused["live_enabled"] is paused["allow_options"] is False
        assert exchange(backtest_config(), path="/api/backtest", expected=503) == {
            "error": "BACKTEST_ENGINE_UNAVAILABLE", "reason": "DEPENDENCY_UNAVAILABLE"}
        assert exchange() == paused

        # Explicit read of the saved strategy, independent of the failed trend backtest.
        replay = exchange(path="/api/strategy-replay")
        assert replay == dict(
            mode="STRATEGY_REPLAY", config=paused["config"],
            first_frame=dict(route="US-S", currency="USD", at="2026-03-09T13:30:00.000Z",
                             model="offline", min_move_bps=0, action="BUY", price_minor=1000, reference_minor=990),
            outcome="FILLED", reason=None, end_reason="STOP_LOSS",
            end_at="2026-03-09T13:30:03.000Z", end_price_minor=950,
            shares=10, fees_minor=100, net_minor=-600)
        after = exchange()
        assert after == paused
        assert "start" in after["allowed_actions"]

        stopped = exchange({"action": "stop"})
        assert (stopped["status"], stopped["stop_reason"]) == ("STOPPED", "STOP")
        assert stopped["allowed_actions"] == []

    with foreground("existing") as second:
        assert second != first and os.path.samestat(original, DB.stat())
        reopened = exchange()
        assert reopened["logs"][-1]["code"] == "RECONCILED"
        assert dict(reopened, logs=reopened["logs"][:-1]) == stopped
        assert exchange(backtest_config(), path="/api/backtest", expected=503) == {
            "error": "BACKTEST_ENGINE_UNAVAILABLE", "reason": "DEPENDENCY_UNAVAILABLE"}
        assert exchange() == reopened
