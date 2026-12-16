"""Local SIM-02 inputs. Only the trusted harness supplies grants and reviews."""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from hashlib import sha256

from backend.data.market_quotes import screen


DOMAIN = ("SIMULATOR", "A")
STOCKS = ("US-S", "HK-S")


def require(ok, code):
    if not ok:
        raise ValueError(code)


def identifier(value):
    return type(value) is str and value.isascii() and value.isprintable() and bool(value.strip())


def instant(value):
    require(type(value) is str, "CLOCK_UNTRUSTED")
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError("CLOCK_UNTRUSTED") from None
    require(value.endswith("Z") and
            timestamp.isoformat(timespec="milliseconds").replace("+00:00", "Z") == value,
            "CLOCK_UNTRUSTED")
    return timestamp


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


@dataclass(frozen=True, slots=True)
class Config:
    environment: str
    account_id: str
    live_enabled: bool
    allow_options: bool
    route: str

    def check(self):
        require(type(self.environment) is str and type(self.account_id) is str
                and (self.environment, self.account_id) == DOMAIN
                and self.live_enabled is False and self.allow_options is False, "CONFIG_UNSAFE")
        require(type(self.route) is str, "ROUTE_MISMATCH")
        require(self.route not in ("US-C", "US-P", "HK-C", "HK-P"), "OPTIONS_DISABLED")
        require(self.route in STOCKS, "ROUTE_MISMATCH")


@dataclass(frozen=True, slots=True)
class Order:
    """The only simulated instruction is a local stock BUY LIMIT DAY."""

    ref: str
    route: str
    raw: bytes
    qty: int
    lots: int
    price_minor: int

    def digest(self):
        require(identifier(self.ref) and type(self.route) is str and type(self.raw) is bytes
                and all(type(n) is int and 0 < n <= 999_999_999
                        for n in (self.qty, self.lots, self.price_minor)), "ORDER_INVALID")
        fields = asdict(self)
        fields["raw"] = sha256(self.raw).hexdigest()
        return sha256(encode(dict(environment="SIMULATOR", account_id="A",
                                  instruction="BUY_LIMIT_DAY", **fields))).hexdigest()

    def screen_at(self, route, at):
        require(self.route == route, "ROUTE_MISMATCH")
        quote = screen(route, at, self.raw)
        require(quote.contract_status == "CONTRACT_VALID", "OPTIONS_DISABLED")
        # DATA-02 has validated the closed schema, units, six references and session.
        snapshot = json.loads(self.raw.decode("utf-8"))["snapshot"]
        require(snapshot["side"] == "BUY" and self.qty == snapshot["qty"]
                and self.lots == snapshot["lots"] and self.price_minor == snapshot["price_minor"],
                "ORDER_MISMATCH")
        return snapshot


@dataclass(frozen=True, slots=True)
class Grant:
    """Independent local record of the original decision and consumed attempt."""

    issuer: str
    order_digest: str
    authorization_id: str
    attempt_id: str
    reservation_id: str
    owner: str
    epoch: int
    risk_version: int
    valid_from: str
    expires_at: str
    lease_end: str

    def check(self, order):
        require(type(self.issuer) is str and self.issuer == "synthetic-risk"
                and all(identifier(v) for v in (self.authorization_id, self.attempt_id,
                                                 self.reservation_id, self.owner))
                and type(self.order_digest) is str and self.order_digest == order.digest()
                and all(type(n) is int and n > 0 for n in (self.epoch, self.risk_version)),
                "GRANT_INVALID")
        require(instant(self.valid_from) < min(instant(self.expires_at), instant(self.lease_end)),
                "GRANT_INVALID")

    def digest(self):
        return sha256(encode(asdict(self))).hexdigest()


@dataclass(frozen=True, slots=True)
class Review:
    """A fresh independent read under the harness lock. Missing flags fail closed."""

    now: str
    grant_digest: str
    epoch: int
    risk_version: int
    consumed: bool
    reserved: bool
    limits_ok: bool
    entitled: bool
    healthy: bool
    revoked: bool
    frozen: bool
    halted: bool

    def check(self, grant):
        now = instant(self.now)
        require(type(self.grant_digest) is str and self.grant_digest == grant.digest()
                and type(self.epoch) is int and self.epoch == grant.epoch
                and type(self.risk_version) is int and self.risk_version == grant.risk_version
                and self.consumed is True and self.reserved is True and self.limits_ok is True
                and self.entitled is True and self.healthy is True
                and self.revoked is False and self.frozen is False and self.halted is False,
                "PROOF_INVALID")
        require(instant(grant.valid_from) <= now < min(instant(grant.expires_at),
                                                       instant(grant.lease_end)), "GRANT_EXPIRED")
