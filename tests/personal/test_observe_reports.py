"""Observer controls only. Never launch the browser or a service during these checks."""
import sqlite3
import subprocess
from contextlib import closing
from unittest.mock import Mock

import pytest

import observe_reports as reports
from backend.personal.engine import Engine


@pytest.mark.parametrize("case, browser, commits, rows, verdict", [
    ("clean", "PASS", "PASS", "PASS", "PASS"),
    ("browser_error", "FAIL", "PASS", "PASS", "FAIL"),
    ("missing_marker", "UNKNOWN", "PASS", "PASS", "BLOCKED"),
    ("lost_path", "PASS", "PASS", "PASS", "BLOCKED"),
    ("lost_table", "PASS", "PASS", "PASS", "BLOCKED"),
    ("restored", "PASS", "FAIL", "PASS", "FAIL"),
    ("both", "FAIL", "FAIL", "FAIL", "FAIL"),
    ("lost_version", "PASS", "UNKNOWN", "PASS", "BLOCKED"),
    ("changed_then_lost", "PASS", "UNKNOWN", "FAIL", "FAIL"),
])
def test_report_observer(tmp_path, monkeypatch, case, browser, commits, rows, verdict):
    path = tmp_path / "data" / "demo.sqlite3"
    path.parent.mkdir()
    versions = []
    read = reports.data_version

    def version(db):
        assert not db.in_transaction
        versions.append(db)
        if len(versions) == 2 and case in ("lost_version", "changed_then_lost"):
            raise sqlite3.OperationalError("version unavailable")
        return read(db)

    def run(command, **kwargs):
        if case == "restored":
            # Separate commits returning to the exact starting bytes still change data_version.
            initial = writer._load()
            writer.control({"action": "start"})
            with writer._write():
                writer._save(initial)
        elif case in ("both", "changed_then_lost"):
            writer.control({"action": "start"})
            writer.tick()
        elif case == "lost_path":
            monkeypatch.setattr(reports, "identity", Mock(side_effect=FileNotFoundError()))
        elif case == "lost_table":
            monkeypatch.setitem(reports.QUERIES, "core_book", "SELECT * FROM unavailable")
        marker = b"" if case == "missing_marker" else (reports.SUCCESS + "\n").encode()
        return subprocess.CompletedProcess(command, 1 if case in ("both", "browser_error") else 0, marker)

    launch = Mock(side_effect=run)
    monkeypatch.setattr(reports, "data_version", version)
    monkeypatch.setattr(subprocess, "run", launch)
    monkeypatch.setattr(reports, "DATABASE", path)
    shots = tmp_path / "shots" if case == "clean" else None
    with closing(Engine(path, db_mode="new")) as writer:
        result = reports.observe(path, shots)
    command = ["node", "personal/browser.mjs", "BROKER_REPORTS"]
    if shots:
        command.extend(["--screenshots", str(shots.resolve())])
    launch.assert_called_once_with(command, cwd=reports.ROOT / "apps/web", stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, check=False)
    assert len(versions) == 2 and versions[0] is versions[1]
    assert result["identity"] == ("UNKNOWN" if case == "lost_path" else "PASS")
    assert result["browser"] == browser and result["commits"] == commits
    assert result["rows"] == dict(demo=rows, core_book="UNKNOWN" if case == "lost_table" else rows,
                                  core_journal=rows)
    assert result["verdict"] == verdict
    if commits == "UNKNOWN":
        assert result["after"] is None and "version unavailable" in result["errors"][0]


def test_no_browser_without_fresh_pause(tmp_path, monkeypatch):
    path = tmp_path / "demo.sqlite3"
    launch = Mock()
    monkeypatch.setattr(subprocess, "run", launch)
    missing = reports.observe(path)
    assert not path.exists()
    with closing(Engine(path, db_mode="new")) as writer:
        writer.control({"action": "start"})
        writer.control({"action": "pause"})
        reused = reports.observe(path)
    for result in (missing, reused):
        assert result["browser"] == "NOT_RUN" and result["verdict"] == "BLOCKED"
        assert result["errors"] and result["commits"] == "UNKNOWN"
    launch.assert_not_called()
