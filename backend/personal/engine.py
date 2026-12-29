"""Single local writer. Never open a broker or reconstruct a missing attempt on restart."""
import fcntl
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from backend.backtest.personal import frame
from backend.core import personal as book
from backend.data.outbox import SCOPE, digest
from backend.simulator.markets.evidence import encode, instant, require

from .broker import Broker, FEE, Simulator, quote_bytes, verified_fill


DEFAULT = dict(strategy="demo", model="offline", route="US-S", qty=10, max_shares=200,
               max_order_minor=500000, stop_loss_bps=500, min_move_bps=0)
CURRENCY = {"US-S": "USD", "HK-S": "HKD"}
ACTIONS = {"PAUSED": ["configure", "start", "stop"], "RUNNING": ["pause", "stop"],
           "REVIEW": [], "STOPPED": [], "COMPLETE": ["stop"]}


def settings(value):
    require(type(value) is dict and set(value) in (set(DEFAULT), set(DEFAULT) - {"min_move_bps"})
            and value["model"] == "offline" and value["strategy"] == "demo"
            and value["route"] in ("US-S", "HK-S"), "INVALID_CONFIG")
    for field in ("qty", "max_shares", "max_order_minor", "stop_loss_bps"):
        require(type(value[field]) is int and 0 < value[field] <= 999_999_999, "INVALID_CONFIG")
    move = value.get("min_move_bps", 0)
    require(type(move) is int and 0 <= move <= 10000 and value["stop_loss_bps"] <= 10000
            and (value["route"] == "US-S" or value["qty"] % 100 == 0), "INVALID_CONFIG")
    return dict(value, min_move_bps=move)


def record(state, code):
    state["logs"].append(dict(code=code, at=datetime.now(timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")))
    del state["logs"][:-100]


def intent(config, tick):
    # One opening decision per account, strategy, route and synthetic instant.
    return digest([*SCOPE, config["strategy"], config["route"], tick["at"]])


def position(snapshot, tick):
    ccy = CURRENCY[tick["route"]]
    account, = [a for a in snapshot["accounts"] if a["currency"] == ccy]
    fills = [f for f in snapshot["fills"] if f["currency"] == ccy]
    cost = sum(f["qty"] * f["price_minor"] for f in fills)
    loss = max(0, cost - account["shares"] * tick["price_minor"])
    return account, cost, loss


def stop_reached(snapshot, tick, config):
    price = tick.get("price_minor")
    require(tick["route"] == config["route"] and type(price) is int and price > 0
            and (tick["route"] != "HK-S" or price % 5 == 0), "INVALID_QUOTE")
    _, cost, loss = position(snapshot, tick)
    return cost > 0 and loss * 10000 >= config["stop_loss_bps"] * cost


class Engine:
    def __init__(self, path):
        path = Path(path)
        new = not path.exists()
        self.file = path.open("xb" if new else "r+b")
        self.db = None
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.db = sqlite3.connect(path, isolation_level=None, timeout=1)
            with self._write():
                if new:
                    book.initialize(self.db)
                    self.db.execute("CREATE TABLE demo(id INTEGER PRIMARY KEY CHECK(id=1), body BLOB, seal TEXT)")
                    self._save(dict(status="PAUSED", config=DEFAULT, orders=[], quotes=[], logs=[],
                                    valuation_invalid=False, stop_reason=None))
                else:
                    self._recover()
        except BaseException:
            self.close()
            raise

    def close(self):
        if self.db is not None:
            self.db.close()
        self.file.close()

    @contextmanager
    def _write(self):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            yield

    def _save(self, state):
        self.db.execute("INSERT OR REPLACE INTO demo VALUES(1,?,?)", (encode(state), digest(state)))

    def _load(self):
        raw, seal = self.db.execute("SELECT body,seal FROM demo WHERE id=1").fetchone()
        state = json.loads(raw)
        require(digest(state) == seal, "OMS_HISTORY_CHANGED")
        settings(state["config"])
        return state

    def _recover(self):
        s = self._load()
        snapshot = book.snapshot(self.db)
        pending, fills = [], []
        require(len(s["orders"]) <= 1, "AMBIGUOUS_ATTEMPT")
        for row in s["orders"]:
            tick = {k: row[k] for k in ("route", "at", "price_minor")}
            require(row["raw"] == s["opening_quote"]
                    and row["key"] == intent(row["config"], tick)
                    and row["order_id"] == "I" + row["key"], "INTENT_CONFLICT")
            if row["status"] == "FILLED":
                require(row["state"]["reserved"] == 0, "HOLD_MISMATCH")
                fills.append(verified_fill(row))
            elif row["status"] == "REJECTED":
                require("state" not in row and "attempt" not in row, "REJECTION_CONFLICT")
            else:
                pending.append(row)
            if not pending:
                require(s["quotes"][:1] == [tick], "CURSOR_MISMATCH")
        require(fills == snapshot["fills"], "LEDGER_MISMATCH")
        # Older REVIEW records have no durable valuation flag. Their bounded
        # log cannot prove the last mark is still usable for an open position.
        if "valuation_invalid" not in s:
            s["valuation_invalid"] = s["status"] == "REVIEW" and bool(fills)
        require(type(s["valuation_invalid"]) is bool and
                (not s["valuation_invalid"] or (s["status"] == "REVIEW" and bool(fills))),
                "VALUATION_STATE_MISMATCH")
        if s["status"] != "STOPPED":
            s["stop_reason"] = None
        elif "stop_reason" not in s:
            s["stop_reason"] = next((entry["code"] for entry in reversed(s["logs"])
                                     if entry["code"] in ("STOP_LOSS", "STOP")), None)
        quotes = [json.loads(raw) for raw, in self.db.execute(
            "SELECT original FROM core_journal WHERE kind='MARK' ORDER BY seq")]
        require(quotes == s["quotes"], "CURSOR_MISMATCH")
        if pending:
            require(not quotes, "CURSOR_MISMATCH")
            if pending[0]["status"] == "CONFIRMED":
                self._book(s, pending[0])
            else:
                s["status"] = "REVIEW"
                record(s, "UNRESOLVED_ATTEMPT")
        if s["status"] == "RUNNING":
            s["status"] = "PAUSED"
        if s["status"] != "REVIEW":
            record(s, "RECONCILED")
        self._save(s)

    def state(self):
        s = self._load()
        s.pop("opening_quote", None)
        snap = book.snapshot(self.db)
        # One opening, one strategy and one market per file. Preserve the
        # journal and the last verified quote, mask only price-dependent values.
        if s["valuation_invalid"]:
            for metric in snap["metrics"]:
                metric.update(net_minor=None, return_bps=None, max_drawdown_bps=None)
        for a in snap["accounts"]:
            a["reserved_minor"] = sum(r.get("state", {}).get("reserved", 0)
                                      for r in s["orders"] if r["currency"] == a["currency"])
        visible = ("order_id", "strategy", "route", "currency", "at", "qty", "price_minor", "status", "reason")
        s["orders"] = [{k: r[k] for k in visible} for r in s["orders"]]
        return dict(s, **snap, environment=SCOPE[0], account_id=SCOPE[1],
                    allowed_actions=list(ACTIONS[s["status"]]), live_enabled=False, allow_options=False)

    def _resume(self, s):
        require(not s["valuation_invalid"], "INVALID_QUOTE")
        snapshot = book.snapshot(self.db)
        if snapshot["fills"]:
            last = self.db.execute("SELECT original FROM core_journal WHERE kind='MARK' "
                                   "ORDER BY seq DESC LIMIT 1").fetchone()
            require(last and s["quotes"] and json.loads(last[0]) == s["quotes"][-1], "CURSOR_MISMATCH")
            if stop_reached(snapshot, s["quotes"][-1], s["config"]):
                s.update(status="STOPPED", stop_reason="STOP_LOSS")
                return
        s["status"] = "RUNNING"

    def control(self, request):
        require(type(request) is dict, "INVALID_CONTROL")
        action = request.get("action")
        with self._write():
            s = self._load()
            require(action in ACTIONS[s["status"]], "CONTROL_DENIED")
            if action == "configure":
                require(set(request) == {"action", "config"}, "INVALID_CONTROL")
                config = settings(request["config"])
                if s["quotes"]:
                    require(config["route"] == s["config"]["route"], "ROUTE_LOCKED")
                    if book.snapshot(self.db)["fills"]:
                        require(config["stop_loss_bps"] <= s["config"]["stop_loss_bps"], "STOP_LOCKED")
                s["config"] = config
            else:
                require(set(request) == {"action"}, "INVALID_CONTROL")
                if action == "start":
                    self._resume(s)
                elif action == "stop":
                    s.update(status="STOPPED", stop_reason="STOP")
                else:
                    s["status"] = "PAUSED"
            record(s, s["stop_reason"] or action.upper())
            self._save(s)
        return self.state()

    def _read(self, key, ref):
        s = self._load()
        require(self.db.in_transaction and s["status"] == "RUNNING", "STOPPED")
        rows = [r for r in s["orders"] if r["key"] == key or r["order_id"] == ref]
        require(all(r in rows or r["status"] in ("REJECTED", "FILLED") for r in s["orders"]),
                "PENDING_ORDER")
        if not rows:
            return None
        row, = rows
        require((row["key"], row["order_id"], row["config"]) == (key, ref, s["config"]),
                "INTENT_CONFLICT")
        return row

    def _account(self, tick):
        state = self._load()
        require(self.db.in_transaction and state["status"] == "RUNNING", "STOPPED")
        history = state["opening_quote"].encode()
        require(json.loads(history)["snapshot_id"] == digest(tick), "STALE_QUOTE")
        snapshot = book.snapshot(self.db)
        account, _, loss = position(snapshot, tick)
        recent = sum(f["currency"] == account["currency"] and
                     0 <= (instant(tick["at"]) - instant(f["at"])).total_seconds() < 60
                     for f in snapshot["fills"])
        return state["config"], history, account["cash_minor"], account["shares"], recent, loss

    def _mark(self, s, tick, reason):
        require(book.mark(self.db, tick) == "MARKED", "DUPLICATE_FRAME")
        s["quotes"].append(tick)
        record(s, reason)

    def _book(self, s, row):
        require(row["status"] == "CONFIRMED" and row["config"] == s["config"]
                and row["state"]["reserved"] == row["qty"] * row["price_minor"], "HOLD_MISMATCH")
        require(book.post(self.db, verified_fill(row)) == "BOOKED", "POSTING_CONFLICT")
        row["state"].update(status="FILLED", reserved=0)
        row["status"] = "FILLED"
        self._mark(s, {k: row[k] for k in ("route", "at", "price_minor")}, "FILLED")

    def redeliver(self, ref, raw):
        """Internal exact replay only. A conflicting delivery stops the session."""
        try:
            with self._write():
                s = self._load()
                row, = [r for r in s["orders"] if r["order_id"] == ref]
                require(row["status"] == "FILLED" and row["callback"].encode() == raw,
                        "CALLBACK_MISMATCH")
                require(book.post(self.db, verified_fill(row)) == "DUPLICATE", "POSTING_CONFLICT")
                record(s, "DUPLICATE")
                self._save(s)
        except Exception as exc:
            self._halt(exc)
            raise

    def _halt(self, exc):
        with self._write():
            s = self._load()
            s.update(status="REVIEW", stop_reason=None)
            code = str(exc)
            if isinstance(exc, ValueError) and code == "INVALID_QUOTE" and any(
                    row["status"] == "FILLED" for row in s["orders"]):
                s["valuation_invalid"] = True
            record(s, code if code.isascii() and code.isidentifier() and code.isupper() else "REVIEW")
            self._save(s)

    def tick(self):
        try:
            self._step()
        except Exception as exc:
            self._halt(exc)
            raise

    def _step(self):
        with self._write():
            s = self._load()
            if s["status"] != "RUNNING":
                return
            cfg = s["config"]
            route = cfg["route"]
            index = sum(q["route"] == route for q in s["quotes"])
            point = frame(route, index, cfg.copy())
            if point is None:
                s["status"] = "COMPLETE"
                record(s, "COMPLETE")
                self._save(s)
                return
            signal = point["signal"]
            tick = dict(route=route, at=point["at"], price_minor=point.get("price_minor"))
            require(type(signal) is dict and set(signal) == {"action", "qty"}
                    and type(signal["qty"]) is int and (signal == dict(action="HOLD", qty=0)
                    or (index == 0 and signal == dict(action="BUY", qty=cfg["qty"]))), "INVALID_SIGNAL")
            if stop_reached(book.snapshot(self.db), tick, cfg):
                s.update(status="STOPPED", stop_reason="STOP_LOSS")
                self._mark(s, tick, "STOP_LOSS")
                self._save(s)
                return
            if signal["action"] == "HOLD":
                self._mark(s, tick, "HOLD")
                self._save(s)
                return
            key = intent(cfg, tick)
            ref = "I" + key
            require(not s["orders"], "INTENT_CONFLICT")
            s["opening_quote"] = quote_bytes(cfg, tick).decode()
            self._save(s)
            broker: Broker = Simulator(cfg, tick, key, ref, self._read, lambda: self._account(tick))
            row = broker.issue()
            row.update(tick, key=key, order_id=ref, execution_id="X" + key, strategy=cfg["strategy"],
                       config=cfg, signal=signal, currency=CURRENCY[route], qty=cfg["qty"], fee_minor=FEE)
            s["orders"].append(row)
            if row["status"] == "REJECTED":
                self._mark(s, tick, row["reason"])
                if row["reason"] != "LIMIT_EXCEEDED":
                    s["status"] = "REVIEW"
            else:
                record(s, "READY")
            self._save(s)
        if row["status"] == "REJECTED":
            return
        # Each stage reads committed facts. No external send until ATTEMPTED commits.
        for stage in (broker.claim, broker.execute):
            with self._write():
                s = self._load()
                s["orders"][-1] = stage()
                record(s, s["orders"][-1]["status"])
                self._save(s)
        with self._write():
            s = self._load()
            self._book(s, s["orders"][-1])
            self._save(s)
