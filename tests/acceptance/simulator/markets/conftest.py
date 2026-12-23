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
