"""Observe one BROKER_REPORTS run against the already running personal service."""
import argparse
import json
import sqlite3
import stat
import subprocess
from contextlib import closing
from os.path import samestat
from pathlib import Path

from backend.core import personal as book
from backend.data.outbox import digest
from backend.personal.engine import DEFAULT
from backend.simulator.markets.evidence import encode
from personal_evidence import QUERIES, data_version

ROOT = Path(__file__).resolve().parents[2]
DATABASE = Path("/work/demo.sqlite3")
SUCCESS = "BROKER_REPORTS · 1 read, 2 sources, no control requests"


def identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_size:
        raise ValueError("INVALID_DATABASE")
    return info


def baseline(db):
    # End this snapshot before Node starts. A pinned read could hide or block commits.
    with db:
        db.execute("BEGIN")
        rows = {name: db.execute(sql).fetchall() for name, sql in QUERIES.items()}
        initial = dict(status="PAUSED", config=DEFAULT, orders=[], quotes=[], logs=[],
                       valuation_invalid=False, stop_reason=None)
        if rows["demo"] != [(1, encode(initial), digest(initial))]:
            raise ValueError("NOT_INITIAL_PAUSE")
        # Replay validates the opening bytes, currency balances and journal chain.
        ledger = book.snapshot(db)
        (book_id, _, revision, head), = rows["core_book"]
        opening = [dict(currency=c, cash_minor=1_000_000, shares=0) for c in ("USD", "HKD")]
        if (book_id != 1 or revision != 0 or rows["core_journal"]
                or ledger != dict(accounts=opening, fills=[], metrics=[])):
            raise ValueError("NOT_OPENING_BOOK")
    return rows, head


def browser(result, shots):
    command = ["node", "personal/browser.mjs", "BROKER_REPORTS"]
    if shots is not None:
        directory = shots.resolve(strict=False)
        if (not shots.is_absolute() or shots.is_symlink() or directory.exists()
                or not directory.parent.is_dir() or directory.is_relative_to(ROOT)
                or directory.is_relative_to(DATABASE.parent)):
            raise ValueError("INVALID_SCREENSHOT_DIRECTORY")
        command.extend(["--screenshots", str(directory)])
    result["browser"] = "UNKNOWN"
    run = subprocess.run(command, cwd=ROOT / "apps/web", stdin=subprocess.DEVNULL,
                         stdout=subprocess.PIPE, check=False)
    result["returncode"] = run.returncode
    result["stdout"] = run.stdout.decode("utf-8", errors="replace").splitlines()
    if run.returncode:
        result["browser"] = "FAIL"
    elif result["stdout"] == [SUCCESS]:
        result["browser"] = "PASS"
    else:
        result["errors"].append("browser: missing unique completion marker")


def observe(path, shots=None):
    result = dict(browser="NOT_RUN", before=None, after=None, commits="UNKNOWN", identity="UNKNOWN",
                  rows={key: "UNKNOWN" for key in QUERIES}, errors=[])

    def missing(stage, error):
        result["errors"].append(f"{stage}: {type(error).__name__}: {error}")

    stage = "baseline"
    try:
        original = identity(path)
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            result["before"] = data_version(db)
            rows, result["opening_head"] = baseline(db)
            if not samestat(original, identity(path)):
                raise ValueError("DATABASE_CHANGED_BEFORE_BROWSER")
            result["database"] = [original.st_dev, original.st_ino]
            try:
                browser(result, shots)
            except Exception as error:
                missing("browser", error)

            # Even a late browser assertion or missing marker cannot erase a ledger change.
            stage = "after"
            try:
                with db:
                    db.execute("BEGIN")
                    for name, sql in QUERIES.items():
                        try:
                            current = db.execute(sql).fetchall()
                            result["rows"][name] = "PASS" if current == rows[name] else "FAIL"
                        except sqlite3.Error as error:
                            missing(name, error)
            except Exception as error:
                missing("snapshot", error)
            try:
                result["after"] = data_version(db)
                result["commits"] = "PASS" if result["before"] == result["after"] else "FAIL"
            except Exception as error:
                missing("data_version", error)
            if not samestat(original, identity(path)):
                raise ValueError("DATABASE_CHANGED_AFTER_BROWSER")
            result["identity"] = "PASS"
    except Exception as error:
        missing(stage, error)

    checks = (result["browser"], result["identity"], result["commits"], *result["rows"].values())
    if "FAIL" in checks:
        result["verdict"] = "FAIL"
    elif result["errors"] or any(check != "PASS" for check in checks):
        result["verdict"] = "BLOCKED"
    else:
        result["verdict"] = "PASS"
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--screenshots", type=Path)
    report = observe(DATABASE, parser.parse_args().screenshots)
    print(json.dumps(report, ensure_ascii=False))
    raise SystemExit({"PASS": 0, "FAIL": 1, "BLOCKED": 2}[report["verdict"]])
