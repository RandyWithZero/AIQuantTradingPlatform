"""Only the isolated Ops data runner may open the temporary databases."""
import os

import pytest

from tests.core_markets.conftest import account  # noqa: F401
from tests.core_markets.test_booking import lab  # noqa: F401
from tests.oms.conftest import db  # noqa: F401


@pytest.fixture(scope="session", autouse=True)
def isolated():
    required = dict(DATA01_OPS_TEST="1", MODE="SIMULATOR", ACCOUNT_ID="A",
                    LIVE_ENABLED="false", ALLOW_OPTIONS="false", PGHOST="/run/data01")
    if any(os.getenv(k) != v for k, v in required.items()):
        pytest.skip("NOT RUN outside the offline simulator")


@pytest.fixture(scope="session")
def active(isolated):
    from uuid import uuid4

    from tests.oms.conftest import connect
    from tests.oms.test_handoff import Lab

    schema = "watch_" + uuid4().hex
    with connect(schema) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
        try:
            yield funded(Lab(conn, schema, "LOST"))
        finally:
            conn.execute(f"DROP SCHEMA {schema} CASCADE")


def funded(t):
    from tests.core_markets.test_booking import matched, start
    from .observer import install

    book = start(t)
    for route in ("US-S", "HK-S"):
        book.receive(t.db, **matched(t, route))
        assert book.recover(t.db) == "BOOKED"
    install(t.db)
    return t, book


@pytest.fixture
def legacy_writes():
    """Overridden by the offline suite that also opens the original OMS and Core."""
    return None


@pytest.fixture
def custody(request, active, tmp_path, legacy_writes):
    """Wrap each original option vector including its rejects and replays."""
    from .observer import observe
    from .plan import OPTIONS, QUOTES, quote

    params = request.node.callspec.params
    case = params.get("case")
    r = QUOTES[case]["route"] if case else params["route"]
    if r not in OPTIONS:
        yield []
        return
    originals = [quote(case or "Q-" + r)]
    step = "refusal" if case and QUOTES[case]["expected"] != "OPTIONS_DISABLED" else "preview"
    target = params.get("target")
    if target:
        step = "misroute"
        case = r + ("-MIMIC" if target == "MIMIC" else "-TO-" + target)
    elif "mode" in params:
        mode = params["mode"]
        step = "trial" if mode.startswith("C") else "restore"
        case = r + "-" + mode
    elif not case:
        case = r + ("-UNITS" if request.node.originalname == "test_units" else "-PREVIEW")
    with observe(active, tmp_path / "calls", r, step, case, originals, legacy=legacy_writes, target=target):
        yield originals
