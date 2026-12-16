import asyncio
import json

import pytest
from httpx import ASGITransport, AsyncClient

from backend.core.api import Session, create_app
from backend.core.contracts import SCOPE, SOURCE

PATH = "/v1/SIMULATOR/accounts/A"


@pytest.fixture
def api(ledger):
    sessions = {
        "synthetic-reader": Session(SCOPE, "VIEWER", frozenset({"account:read"})),
        "synthetic-audit": Session(SCOPE, "AUDITOR", frozenset({"audit:read"})),
        "wrong-role": Session(SCOPE, "STRATEGY", frozenset({"account:read"})),
        "wrong-scope": Session(("PAPER", "A"), "VIEWER", frozenset({"account:read"})),
    }
    access = []
    app = create_app(ledger, resolve=sessions.get, record_access=access.append)

    async def request(method, path, **kwargs):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://local") as client:
            return await client.request(method, path, **kwargs)

    def get(path, **kwargs):
        return asyncio.run(request("GET", path, **kwargs))

    return get, access, request


@pytest.mark.parametrize("path,token", [
    (PATH, None), (PATH, "invalid"), (PATH, "wrong-role"), (PATH, "wrong-scope"),
    (PATH, "synthetic-audit"), (PATH + "/audit", "synthetic-reader"),
    (PATH.replace("SIMULATOR", "PAPER"), "synthetic-reader"),
    (PATH.replace("SIMULATOR", "LIVE"), "synthetic-reader"),
    (PATH[:-1] + "B", "synthetic-reader"), (PATH + "?account_id=B", "synthetic-reader"),
    (PATH[:-1] + "B/audit", "synthetic-audit"),
])
def test_uniform_denial(api, path, token):
    get, access, _ = api
    headers = {"X-Role": "AUDITOR", "X-Account-Id": "A"}
    if token:
        headers["Authorization"] = "Bearer " + token
    response = get(path, headers=headers)
    assert response.status_code == 403 and response.json() == {"detail": "FORBIDDEN"}
    assert access[-1]["scope"] is None and access[-1]["result"] == "FORBIDDEN"
    if token:
        assert token not in json.dumps(access)


def test_ambiguous_session(api):
    get, _, _ = api
    header = ("Authorization", "Bearer synthetic-reader")
    assert get(PATH, headers=[header, header]).status_code == 403


def test_read_only_scoped_api(api, ledger, chain):
    get, access, request = api
    ledger.consume(json.dumps(chain[4]).encode(), source=SOURCE, callback_id="original-1")
    response = get(PATH, headers={"Authorization": "Bearer synthetic-reader"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.json() == ledger.account()
    response = get(PATH + "/audit", headers={"Authorization": "Bearer synthetic-audit"})
    assert response.json() == ledger.audit()
    assert response.json()[0]["result"] == "BOOKED"
    assert [row["action"] for row in access] == ["account:read", "audit:read"]
    assert "synthetic-" not in json.dumps(access)
    assert asyncio.run(request("POST", PATH)).status_code == 405
    assert get("/docs").status_code == 404


def test_never_serves_unverified_balances(api, ledger, chain):
    get, _, _ = api
    ledger.consume(json.dumps(chain[4]).encode(), source=SOURCE, callback_id="original-1")
    ledger._journal = ()
    response = get(PATH, headers={"Authorization": "Bearer synthetic-reader"})
    assert response.status_code == 503 and response.json() == {"detail": "HOLD"}
