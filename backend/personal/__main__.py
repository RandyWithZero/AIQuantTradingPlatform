"""Local synthetic desk. One event loop serializes controls and order steps."""
import argparse
import json
import re
import sqlite3
import time
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from backend.data.outbox import SCOPE
from backend.simulator.markets.evidence import Config

from .binding_settings import BindingSettings, settings_path
from .engine import ConfigChanged, Engine, ExitUnconfirmed, StopUnconfirmed

HOST = "127.0.0.1"
PORT = 8765
AUTHORITY = f"{HOST}:{PORT}"
ORIGIN = f"http://{AUTHORITY}"
BINDING = "/api/broker-binding"
DIST = Path(__file__).resolve().parents[2] / "apps/web/personal/dist"
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/app.css": ("app.css", "text/css")}


def unique(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("DUPLICATE_KEY")
    return value


class Desk(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *args):
        pass

    def _send(self, status, value, mime="application/json", *, read_id=None, binding_request=None):
        body = value if isinstance(value, bytes) else json.dumps(value, allow_nan=False).encode()
        self.send_response(status)
        if read_id is not None:
            self.send_header("X-State-Proof", sha256(read_id.encode("ascii") + body).hexdigest())
        if binding_request is not None:
            request_id, raw = binding_request
            # ADR 0007. Valid UTF-8 JSON cannot contain a literal NUL.
            message = b"\0".join((b"binding-v1", request_id.encode("ascii"), self.command.encode("ascii"),
                                  BINDING.encode("ascii"), raw, body))
            self.send_header("X-Binding-Proof", sha256(message).hexdigest())
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.end_headers()
        self.wfile.write(body)

    def _local(self):
        return (self.headers.get_all("Host") == [AUTHORITY]
                and self.headers.get_all("Origin", [ORIGIN]) == [ORIGIN]
                and self.headers.get("Sec-Fetch-Site", "none") in ("same-origin", "none"))

    def _binding(self):
        if (any(key in self.headers for key in ("Authorization", "Proxy-Authorization", "Cookie"))
                or len(self.headers.get_all("Sec-Fetch-Site", [])) > 1):
            return self._send(403, {})
        ids = self.headers.get_all("X-Binding-Request", [])
        if ids and (len(ids) != 1 or not re.fullmatch("[0-9a-f]{32}", ids[0])):
            return self._send(400, {})
        if self.command == "GET":
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", ["0"]) != ["0"]:
                return self._send(400, {})
            raw = b""
        else:
            try:
                length, = self.headers.get_all("Content-Length", [])
                content_type, = self.headers.get_all("Content-Type", [])
                if ("Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers
                        or not re.fullmatch(r"application/json(?:\s*;\s*charset=utf-8)?", content_type, re.I)
                        or not re.fullmatch("[0-9]{1,4}", length) or not 0 < int(length) <= 4096):
                    return self._send(400, {})
                raw = self.rfile.read(int(length))
                if len(raw) != int(length):
                    return self._send(400, {})
                command = json.loads(raw.decode(), object_pairs_hook=unique)
            except (ValueError, RecursionError):
                return self._send(400, {"error": "INVALID_BINDING"})
        try:
            binding = self.server.settings.verified()
            result = binding.status() if self.command == "GET" else binding.apply(command)
        except ValueError as exc:
            code = str(exc)
            if code in ("INVALID_BINDING", "INVALID_OPTION"):
                return self._send(400, {"error": code})
            if code in ("STALE_FLOW", "STALE_BINDING", "BINDING_CONFLICT"):
                return self._send(409, {"error": code})
            if code in ("AUTHORIZATION_FAILED", "CONFIRM_FAILED", "UNLINK_FAILED", "BINDING_UNCONFIRMED"):
                return self._send(503, {"error": code})
            return self._send(503, {"error": "BINDING_UNAVAILABLE"})
        return self._send(200, result, binding_request=(ids[0], raw) if ids else None)

    def do_GET(self):
        if not self._local():
            return self._send(403, {})
        if self.path == BINDING:
            return self._binding()
        if self.path == "/api/state":
            ids = self.headers.get_all("X-State-Read", [])
            if ids and (len(ids) != 1 or not re.fullmatch("[0-9a-f]{32}", ids[0])):
                return self._send(400, {})
            return self._send(200, self.server.engine.read_state(), read_id=ids[0] if ids else None)
        if self.path == "/api/strategy-replay":
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", ["0"]) != ["0"]:
                return self._send(400, {})
            try:
                from backend.backtest.strategy_replay import run

                saved = self.server.engine.replay_config()
                result = run(saved.copy())
                if result["mode"] != "STRATEGY_REPLAY" or result["config"] != saved:
                    raise ValueError("REPLAY_CONFIG_MISMATCH")
            except (ImportError, OSError, KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
                return self._send(503, {"error": "STRATEGY_REPLAY_UNAVAILABLE"})
            return self._send(200, result)
        trial = re.fullmatch(r"/api/option-trial/(US-C|US-P|HK-C|HK-P)", self.path)
        if trial:
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", ["0"]) != ["0"]:
                return self._send(400, {})
            try:
                from .option_trial import option_trial

                result = option_trial(trial[1])
            except (ImportError, OSError, KeyError, TypeError, ValueError, OverflowError, RuntimeError):
                return self._send(503, {"error": "OPTION_TRIAL_UNAVAILABLE"})
            return self._send(200, result)
        if self.path == "/api/option-replay":
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", ["0"]) != ["0"]:
                return self._send(400, {})
            try:
                # No engine, account path or request fields enter the replay.
                from .option_view import option_replay

                history = option_replay()
            except (ImportError, OSError, KeyError, TypeError, ValueError, RuntimeError, sqlite3.Error):
                return self._send(503, {"error": "OPTION_REPLAY_UNAVAILABLE"})
            return self._send(200, history)
        if self.path == "/api/broker-reports":
            if "Transfer-Encoding" in self.headers or self.headers.get_all("Content-Length", ["0"]) != ["0"]:
                return self._send(400, {})
            from .broker_view import broker_reports

            try:
                reports = broker_reports()
            except ValueError:
                return self._send(503, {"error": "BROKER_REPORTS_UNAVAILABLE"})
            return self._send(200, reports)
        if self.path not in ASSETS or not self.server.assets:
            return self._send(404, {})
        name, mime = ASSETS[self.path]
        return self._send(200, self.server.assets[name], mime)

    def do_POST(self):
        if not self._local() or self.headers.get("Origin") != ORIGIN:
            return self._send(403, {})
        if self.path == BINDING:
            return self._binding()
        if self.path not in ("/api/control", "/api/backtest"):
            return self._send(404, {})
        backtest = self.path == "/api/backtest"
        try:
            length, = self.headers.get_all("Content-Length", [])
            if (self.headers.get_content_type() != "application/json" or "Transfer-Encoding" in self.headers
                    or not length.isdecimal() or not 0 < int(length) <= 4096):
                return self._send(400, {})
            raw = self.rfile.read(int(length))
            if len(raw) != int(length):
                return self._send(400, {})
            command = json.loads(raw.decode(), object_pairs_hook=unique)
            if backtest:
                from backend.backtest.event_engine import DependencyUnavailable, ReconciliationFailed
                from backend.backtest.offline import run, validate_config

                # Only request errors belong to the 400 path. A queued STOP
                # must not wait for a cold bt import while the desk is running.
                validate_config(command)
                failure = {"error": "BACKTEST_ENGINE_UNAVAILABLE"}
                try:
                    status = self.server.engine.run_status()
                except (KeyError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
                    return self._send(503, dict(failure, reason="STATUS_UNAVAILABLE"))
                if status == "RUNNING":
                    return self._send(503, dict(failure, reason="RUNNING"))
                try:
                    result = run(command)
                except DependencyUnavailable:
                    return self._send(503, dict(failure, reason="DEPENDENCY_UNAVAILABLE"))
                except ReconciliationFailed:
                    return self._send(503, dict(failure, reason="RECONCILIATION_FAILED"))
                except (KeyError, TypeError, ValueError, RuntimeError, OSError, sqlite3.Error):
                    return self._send(503, failure)
            else:
                result = self.server.engine.control(command)
        except ConfigChanged:
            return self._send(409, {"error": "CONFIG_CHANGED"})
        except ExitUnconfirmed:
            return self._send(503, {"error": "EXIT_UNCONFIRMED"})
        except StopUnconfirmed:
            return self._send(503, {"error": "STOP_UNCONFIRMED"})
        except (ValueError, RecursionError):
            return self._send(400, {"error": "INVALID_BACKTEST" if backtest else "CONTROL_DENIED"})
        return self._send(200, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--db-mode", choices=("new", "existing"),
                        help="Require exclusive creation or recovery of an existing database")
    parser.add_argument("--api-only", action="store_true", help="Skip the local web bundle")
    args = parser.parse_args()
    assets = {} if args.api_only else {name: (DIST / name).read_bytes() for name, _ in ASSETS.values()}
    path = settings_path(args.db)
    if args.db_mode == "new" or (args.db_mode is None and not args.db.exists()):
        try:
            path.lstat()
        except FileNotFoundError:
            pass
        else:
            parser.error("new desk requires an unused binding path")
    with HTTPServer((HOST, PORT), Desk) as server, closing(Engine(args.db, db_mode=args.db_mode)) as engine:
        server.engine, server.assets = engine, assets
        server.settings = BindingSettings(path, Config(*SCOPE, False, False, engine.replay_config()["route"]))
        print(f"SIMULATOR/A  {ORIGIN}/", flush=True)
        deadline = None
        while True:
            # Never catch up missed ticks. A confirmed pause/stop fences the next step.
            if engine.run_status() != "RUNNING":
                deadline = None
            elif deadline is None:
                deadline = time.monotonic() + 2
            server.timeout = None if deadline is None else max(0, deadline - time.monotonic())
            server.handle_request()
            if deadline is not None and time.monotonic() >= deadline:
                try:
                    engine.tick()
                except Exception:
                    if engine.state()["status"] != "REVIEW":
                        raise
                deadline = None


if __name__ == "__main__":
    main()
