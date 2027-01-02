"""Single local writer. Never open a broker or reconstruct a missing attempt on restart."""
import fcntl
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from backend.backtest.personal import DEFAULT_MODEL, MODEL_IDS, _tape, frame, model_id
from backend.core import personal as book
from backend.data.outbox import SCOPE, digest
from backend.simulator.markets.evidence import encode, instant, require

from . import exits
from .broker import Broker, FEE, Simulator, quote_bytes, verified_fill


DEFAULT = dict(strategy="demo", model=DEFAULT_MODEL, route="US-S", qty=10, max_shares=200,
               max_order_minor=500000, stop_loss_bps=500, min_move_bps=0)
CURRENCY = {"US-S": "USD", "HK-S": "HKD"}
ACTIONS = {"PAUSED": ["configure", "start", "stop"], "RUNNING": ["pause", "stop"],
           "REVIEW": [], "STOPPED": [], "COMPLETE": ["stop"]}


class ExitUnconfirmed(RuntimeError):
    """An accepted control failed. Do not advertise a definitive rejection."""


class StopUnconfirmed(RuntimeError):
    """STOP committed, but its receipt snapshot could not be verified."""


class ConfigChanged(ValueError):
    """The saved settings changed since editing began or Start was displayed."""


def settings(value, *, stored=False):
    # Only a missing key in a legacy record has a default. Never patch a
    # historical order in place: its original configuration binds the grant.
    if stored and type(value) is dict and "model" not in value:
        value = dict(value, model=DEFAULT_MODEL)
    require(type(value) is dict and set(value) in (set(DEFAULT), set(DEFAULT) - {"min_move_bps"})
            and value["strategy"] == "demo" and value["route"] in ("US-S", "HK-S"), "INVALID_CONFIG")
    model_id(value["model"])
    for field in ("qty", "max_shares", "max_order_minor", "stop_loss_bps"):
        require(type(value[field]) is int and 0 < value[field] <= 999_999_999, "INVALID_CONFIG")
    move = value.get("min_move_bps", 0)
    require(type(move) is int and 0 <= move <= 10000 and value["stop_loss_bps"] <= 10000
            and (value["route"] == "US-S" or value["qty"] % 100 == 0), "INVALID_CONFIG")
    return dict(value, min_move_bps=move)


def _check_config(expected, saved):
    # Reject bool/float aliases before comparing. Keep a legacy snapshot's
    # exact key set: a missing threshold is distinct from an explicit zero.
    settings(expected)
    if expected != saved:
        raise ConfigChanged("CONFIG_CHANGED")


def record(state, code):
    state["logs"].append(dict(code=code, at=datetime.now(timezone.utc).isoformat(
        timespec="milliseconds").replace("+00:00", "Z")))
    del state["logs"][:-100]


def intent(config, tick):
    # One opening decision per account, strategy, route and synthetic instant.
    return digest([*SCOPE, config["strategy"], config["route"], tick["at"]])


def _replay_tick(state, point):
    # A delayed opening can finish after the next slot on this short tape.
    # Do not trade or value an existing position on a pre-fill event.
    if state["orders"] and state["orders"][0]["status"] == "FILLED":
        opening = state["orders"][0]
        require(instant(point["at"]) >= instant(opening.get("decision_at", opening["at"])),
                "CLOCK_REGRESSED")
    return dict(route=state["config"]["route"], at=point["at"], price_minor=point.get("price_minor"))


def position(snapshot, tick):
    ccy = CURRENCY[tick["route"]]
    account, = [a for a in snapshot["accounts"] if a["currency"] == ccy]
    fills = [f for f in snapshot["fills"] if f["currency"] == ccy]
    # A single opening lot. Realized proceeds never change the remaining unit cost.
    cost = account["shares"] * fills[0]["price_minor"] if fills else 0
    loss = max(0, cost - account["shares"] * tick["price_minor"])
    return account, cost, loss


def stop_reached(snapshot, tick, config):
    price = tick.get("price_minor")
    require(tick["route"] == config["route"] and type(price) is int and price > 0
            and (tick["route"] != "HK-S" or price % 5 == 0), "INVALID_QUOTE")
    _, cost, loss = position(snapshot, tick)
    return cost > 0 and loss * 10000 >= config["stop_loss_bps"] * cost


class Engine:
    def __init__(self, path, *, db_mode=None):
        path = Path(path).absolute()
        require(db_mode in (None, "new", "existing"), "INVALID_DB_MODE")
        # Only legacy callers infer the mode. Never retry in the opposite mode.
        new = not path.exists() if db_mode is None else db_mode == "new"
        self.file = path.open("xb" if new else "r+b")
        self.db = None
        try:
            fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if not new:
                require(os.fstat(self.file.fileno()).st_size > 0, "EMPTY_DATABASE")
            # Only xb may create the file. SQLite must fail if it disappeared after locking.
            self.db = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True,
                                      isolation_level=None, timeout=1)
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
        # Only a new explicit decision on this paused snapshot can reduce exposure.
        state.pop("exit_id", None)
        if exits.available(state):
            state["exit_id"] = uuid4().hex
        self.db.execute("INSERT OR REPLACE INTO demo VALUES(1,?,?)", (encode(state), digest(state)))

    def _load(self, *, recovering=False):
        raw, seal = self.db.execute("SELECT body,seal FROM demo WHERE id=1").fetchone()
        state = json.loads(raw)
        require(digest(state) == seal, "OMS_HISTORY_CHANGED")
        config = settings(state["config"], stored=True)
        if not recovering:
            # Recovery needs the exact original bytes for pending order checks.
            state["config"].setdefault("model", config["model"])
        return state

    def _recover(self):
        s = self._load(recovering=True)
        # A foreign tape would reset the per-market cursor to zero on resume.
        route = s["config"]["route"]
        require(all(type(q) is dict and q.get("route") == route for q in s["quotes"]),
                "QUOTE_ROUTE_MISMATCH")
        opening = s.get("first_frame")
        if opening is not None:
            require(type(opening) is dict and opening.get("route") == route
                    and opening.get("currency") == CURRENCY[route], "OPENING_ROUTE_MISMATCH")
            # A historical HOLD may have later rejected exits but no opening order.
            has_buy_order = bool(s["orders"]) and s["orders"][0].get("side", "BUY") == "BUY"
            require(opening.get("model") in MODEL_IDS
                    and opening.get("action") == ("BUY" if has_buy_order else "HOLD"),
                    "OPENING_MODEL_MISMATCH")
            # A BUY records the quote before its first MARK. Its decision and
            # fill can be later than the observation that produced the signal.
            sources = s["quotes"][:1]
            if has_buy_order:
                sources.append(s["orders"][0])
            require(sources, "CURSOR_MISMATCH")
            require(type(opening.get("at")) is str and type(opening.get("price_minor")) is int
                    and all(opening["at"] == row.get("at") and opening["price_minor"] == row.get("price_minor")
                            for row in sources), "OPENING_QUOTE_MISMATCH")
        snapshot = book.snapshot(self.db)
        pending, fills = [], []
        exit_ids = set()
        last_sale = 0
        shares = 0
        for index, row in enumerate(s["orders"]):
            require(not pending, "AMBIGUOUS_ATTEMPT")
            original = settings(row["config"], stored=True)
            # A pending BUY can precede the first MARK, including in legacy stores.
            require(row["route"] == original["route"] == route, "INTENT_CONFLICT")
            if row.get("side") == "SELL":
                token = row["exit_id"]
                require(token not in exit_ids, "INTENT_CONFLICT")
                exit_ids.add(token)
                if row["status"] == "REJECTED":
                    require("attempt" not in row and "callback" not in row and "reserved_shares" not in row,
                            "REJECTION_CONFLICT")
                    continue
                cursor = s["quotes"].index(row["previous"]) + 1
                require(cursor > last_sale, "CURSOR_MISMATCH")
                exits.verify(row, s["quotes"][cursor - 1], fills, shares)
                if row["status"] == "FILLED":
                    require(cursor < len(s["quotes"]) and s["quotes"][cursor] == row["quote"],
                            "CURSOR_MISMATCH")
                    last_sale = cursor
                    shares -= row["qty"]
                    fills.append(exits.verified_fill(row))
                else:
                    require(cursor == len(s["quotes"]) and row["config"] == s["config"],
                            "CURSOR_MISMATCH")
                    pending.append(row)
                continue
            require(index == 0 and row.get("side", "BUY") == "BUY", "AMBIGUOUS_ATTEMPT")
            require(row.get("currency") == CURRENCY[original["route"]], "BUY_CURRENCY_MISMATCH")
            require(original["model"] == "offline", "OPENING_MODEL_MISMATCH")
            if opening is not None:
                require(opening["model"] == original["model"]
                        and opening.get("min_move_bps") == original["min_move_bps"], "OPENING_MODEL_MISMATCH")
            tick = {k: row[k] for k in ("route", "at", "price_minor")}
            require(row["raw"] == s["opening_quote"]
                    and row["key"] == intent(row["config"], tick)
                    and row["order_id"] == "I" + row["key"], "INTENT_CONFLICT")
            if row["status"] == "FILLED":
                require(row["state"]["reserved"] == 0, "HOLD_MISMATCH")
                fills.append(verified_fill(row))
                shares = row["qty"]
            elif row["status"] == "REJECTED":
                require("state" not in row and "attempt" not in row, "REJECTION_CONFLICT")
            else:
                pending.append(row)
            if not pending:
                require(s["quotes"][:1] == [tick], "CURSOR_MISMATCH")
        require(encode(fills) == encode(snapshot["fills"]), "LEDGER_MISMATCH")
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
        self._check_marks(s)
        if pending:
            sale = pending[0].get("side") == "SELL"
            require(sale or not s["quotes"], "CURSOR_MISMATCH")
            if pending[0]["status"] == "CONFIRMED":
                if sale:
                    self._book_exit(s, pending[0])
                else:
                    self._book(s, pending[0])
            else:
                s["status"] = "REVIEW"
                record(s, "UNRESOLVED_ATTEMPT")
        if s["status"] == "RUNNING":
            s["status"] = "PAUSED"
        if s["status"] != "REVIEW":
            record(s, "RECONCILED")
        self._save(s)

    def replay_config(self):
        """Export only validated, saved settings, including the legacy threshold default."""
        return settings(self._load()["config"])

    def run_status(self):
        """Read the sealed desk status without replaying the account journal."""
        status = self._load()["status"]
        require(type(status) is str and status in ACTIONS, "INVALID_RUN_STATUS")
        return status

    def read_state(self):
        """Pin the desk and journal to one GET snapshot, released before socket I/O."""
        self.db.execute("BEGIN")
        with self.db:
            return self.state()

    def state(self):
        s = self._load()
        s.pop("opening_quote", None)
        # Never reconstruct a legacy signal from current settings or order history.
        s.setdefault("first_frame", None)
        snap = book.snapshot(self.db)
        # One opening, one strategy and one market per file. Preserve the
        # journal and the last verified quote, mask only price-dependent values.
        if s["valuation_invalid"]:
            for metric in snap["metrics"]:
                metric.update(net_minor=None, return_bps=None, max_drawdown_bps=None)
        for a in snap["accounts"]:
            a["reserved_minor"] = sum(r.get("state", {}).get("reserved", 0)
                                      for r in s["orders"] if r["currency"] == a["currency"])
            a["reserved_shares"] = sum(r.get("reserved_shares", 0)
                                       for r in s["orders"] if r["currency"] == a["currency"])
        visible = ("order_id", "strategy", "route", "currency", "at", "qty", "price_minor", "status", "reason")
        orders = []
        for row in s["orders"]:
            order = dict({k: row[k] for k in visible}, side=row.get("side", "BUY"), exit_id=row.get("exit_id"))
            # Keep the quote time. Only expose the recorded opening decision, never infer it from a fill.
            if order["side"] == "BUY" and order["status"] == "FILLED" and "decision_at" in row:
                order["decision_at"] = row["decision_at"]
            orders.append(order)
        s["orders"] = orders
        actions = list(ACTIONS[s["status"]])
        if any(r["side"] == "SELL" and r["status"] not in ("FILLED", "REJECTED") for r in s["orders"]):
            actions = []
        if "exit_id" in s and exits.available(s):
            actions.append("exit")
        return dict(s, **snap, environment=SCOPE[0], account_id=SCOPE[1],
                    allowed_actions=actions, live_enabled=False, allow_options=False)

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
        if action == "exit":
            return self._exit(request)
        with self._write():
            s = self._load()
            require(action in ACTIONS[s["status"]], "CONTROL_DENIED")
            require(all(r.get("side") != "SELL" or r["status"] in ("FILLED", "REJECTED")
                        for r in s["orders"]), "CONTROL_DENIED")
            if action == "configure":
                require(set(request) == {"action", "base_config", "config"}, "INVALID_CONTROL")
                _check_config(request["base_config"], s["config"])
                config = settings(request["config"])
                if s["quotes"]:
                    require(config["route"] == s["config"]["route"], "ROUTE_LOCKED")
                    if book.snapshot(self.db)["fills"]:
                        require(config["stop_loss_bps"] <= s["config"]["stop_loss_bps"], "STOP_LOCKED")
                s["config"] = config
            elif action == "start":
                require(set(request) == {"action", "config"}, "INVALID_CONTROL")
                _check_config(request["config"], s["config"])
                self._resume(s)
            else:
                require(set(request) == {"action"}, "INVALID_CONTROL")
                if action == "stop":
                    s.update(status="STOPPED", stop_reason="STOP")
                else:
                    s["status"] = "PAUSED"
            record(s, s["stop_reason"] or action.upper())
            self._save(s)
        if action != "stop":
            return self.state()
        # The stop is durable. A failed read must not undo it or imply denial.
        try:
            return self.state()
        except Exception as exc:
            raise StopUnconfirmed("STOP_UNCONFIRMED") from exc

    def _prepare_exit(self, s, request):
        cfg, previous = s["config"], s["quotes"][-1]
        snapshot = book.snapshot(self.db)
        account, _, _ = position(snapshot, previous)
        qty, shares = request["qty"], account["shares"]
        self._check_history(s, snapshot)
        if stop_reached(snapshot, previous, cfg):
            s.update(status="STOPPED", stop_reason="STOP_LOSS")
            record(s, "STOP_LOSS")
            return False
        tick = None
        if not exits.denial(cfg, qty, shares):
            point = frame(cfg["route"], len(s["quotes"]), cfg.copy())
            if point is not None:
                require(encode(point["signal"]) == encode(dict(action="HOLD", qty=0)), "INVALID_SIGNAL")
                tick = _replay_tick(s, point)
                if stop_reached(snapshot, tick, cfg):
                    s.update(status="STOPPED", stop_reason="STOP_LOSS")
                    self._mark(s, tick, "STOP_LOSS")
                    return False
        row = exits.plan(cfg, request["exit_id"], qty, previous, tick, snapshot["fills"], shares)
        s["orders"].append(row)
        record(s, row["reason"] or "EXIT_READY")
        return row["status"] == "READY"

    def _check_history(self, s, snapshot):
        fills = [exits.verified_fill(r) if r.get("side") == "SELL" else verified_fill(r)
                 for r in s["orders"] if r["status"] == "FILLED"]
        require(encode(fills) == encode(snapshot["fills"]), "LEDGER_MISMATCH")
        self._check_marks(s)

    def _check_marks(self, s):
        marks = [json.loads(raw) for raw, in self.db.execute(
            "SELECT original FROM core_journal WHERE kind='MARK' ORDER BY seq")]
        require(encode(marks) == encode(s["quotes"]), "CURSOR_MISMATCH")

    def _check_exit(self, s, row):
        require(self.db.in_transaction and row is s["orders"][-1] and s["config"] == row["config"]
                and not s["valuation_invalid"] and row["side"] == "SELL"
                and all(r["status"] in ("FILLED", "REJECTED") for r in s["orders"][:-1]),
                "EXIT_MISMATCH")
        snapshot = book.snapshot(self.db)
        self._check_history(s, snapshot)
        previous = s["quotes"][-1]
        account, _, _ = position(snapshot, previous)
        exits.verify(row, previous, snapshot["fills"], account["shares"])
        require(not any(stop_reached(snapshot, tick, s["config"]) for tick in (previous, row["quote"])),
                "STOP_LOSS")
        return account

    def _book_exit(self, s, row):
        require(row["status"] == "CONFIRMED", "EXIT_UNCONFIRMED")
        self._check_exit(s, row)
        require(book.post(self.db, exits.verified_fill(row)) == "BOOKED", "POSTING_CONFLICT")
        row.update(status="FILLED", reserved_shares=0)
        self._mark(s, row["quote"], "EXIT_FILLED")

    def _exit(self, request):
        accepted = False
        try:
            with self._write():
                s = self._load()
                exits.validate_request(s, request)
                accepted = True
                ready = self._prepare_exit(s, request)
                self._save(s)
            if ready:
                for stage in ("READY", "ATTEMPTED", "CONFIRMED"):
                    with self._write():
                        s = self._load()
                        row = s["orders"][-1]
                        require(s["status"] == "PAUSED" and row["exit_id"] == request["exit_id"]
                                and row["qty"] == request["qty"] and row["status"] == stage, "EXIT_MISMATCH")
                        if stage == "CONFIRMED":
                            self._book_exit(s, row)
                        else:
                            account = self._check_exit(s, row)
                            s["orders"][-1] = (exits.claim(row) if stage == "READY"
                                               else exits.execute(row, account["cash_minor"]))
                            record(s, "EXIT_" + s["orders"][-1]["status"])
                        self._save(s)
        except Exception as exc:
            if accepted:
                self._halt(exc)
                raise ExitUnconfirmed("EXIT_UNCONFIRMED") from exc
            raise
        # All writes have committed. A missing reply must neither rewrite the
        # outcome (including STOP_LOSS) nor be reported as a denied request.
        try:
            return self.state()
        except Exception as exc:
            raise ExitUnconfirmed("EXIT_UNCONFIRMED") from exc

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

    def _opening_time(self, route, quote_at):
        """One trusted replay instant per opening. The default tape has no delay."""
        return quote_at

    def _account(self, tick, decision_at):
        state = self._load()
        require(self.db.in_transaction and state["status"] == "RUNNING", "STOPPED")
        history = state["opening_quote"].encode()
        require(json.loads(history)["snapshot_id"] == digest(tick), "STALE_QUOTE")
        snapshot = book.snapshot(self.db)
        account, _, loss = position(snapshot, tick)
        recent = sum(f["currency"] == account["currency"] and
                     0 <= (instant(decision_at) - instant(f["at"])).total_seconds() < 60
                     for f in snapshot["fills"])
        return state["config"], history, account["cash_minor"], account["shares"], recent, loss

    def _mark(self, s, tick, reason):
        require(book.mark(self.db, tick) == "MARKED", "DUPLICATE_FRAME")
        s["quotes"].append(tick)
        record(s, reason)

    def _book(self, s, row):
        require(row["status"] == "CONFIRMED" and row["config"] == s["config"]
                and row["state"]["reserved"] == row["qty"] * row["price_minor"], "HOLD_MISMATCH")
        fill = verified_fill(row)
        tick = {k: row[k] for k in ("route", "at", "price_minor")}
        # Keep both original event times in the same transaction. At equal
        # times the existing BUY then MARK ordering remains authoritative.
        if tick["at"] < fill["at"]:
            self._mark(s, tick, "FILLED")
        require(book.post(self.db, fill) == "BOOKED", "POSTING_CONFLICT")
        row["state"].update(status="FILLED", reserved=0)
        row["status"] = "FILLED"
        if tick["at"] == fill["at"]:
            self._mark(s, tick, "FILLED")

    def redeliver(self, ref, raw):
        """Internal exact replay only. A conflicting delivery stops the session."""
        try:
            with self._write():
                s = self._load()
                row, = [r for r in s["orders"] if r["order_id"] == ref]
                require(row["status"] == "FILLED" and row["callback"].encode() == raw,
                        "CALLBACK_MISMATCH")
                fill = exits.verified_fill(row) if row.get("side") == "SELL" else verified_fill(row)
                require(book.post(self.db, fill) == "DUPLICATE", "POSTING_CONFLICT")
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
            if isinstance(exc, ValueError) and code == "INVALID_QUOTE" and sum(
                    (-1 if row.get("side") == "SELL" else 1) * row["qty"]
                    for row in s["orders"] if row["status"] == "FILLED") > 0:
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
            tick = _replay_tick(s, point)
            require(type(signal) is dict and set(signal) == {"action", "qty"}
                    and type(signal["qty"]) is int and (signal == dict(action="HOLD", qty=0)
                    or (index == 0 and cfg["model"] == "offline"
                        and signal == dict(action="BUY", qty=cfg["qty"]))), "INVALID_SIGNAL")
            if index == 0:
                # Only at slot zero does frame preserve the checked model action
                # verbatim. Capture its immutable tape reference with the same
                # MARK (HOLD) or T1 (BUY), even if risk subsequently denies it.
                s["first_frame"] = dict(tick, currency=CURRENCY[route], model=cfg["model"],
                                        action=signal["action"], min_move_bps=cfg.get("min_move_bps", 0),
                                        reference_minor=_tape(route, index).reference)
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
            decision_at = self._opening_time(route, tick["at"])
            instant(decision_at)
            s["opening_quote"] = quote_bytes(cfg, tick).decode()
            self._save(s)
            broker: Broker = Simulator(cfg, tick, key, ref, self._read,
                                       lambda: self._account(tick, decision_at), decision_at=decision_at)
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
