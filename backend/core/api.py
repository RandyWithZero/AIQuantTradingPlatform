"""Read-only ASGI factory. No default identity, socket, broker or order routes."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response

from .contracts import SCOPE
from .ledger import HistoryError, Ledger


@dataclass(frozen=True)
class Session:
    scope: tuple[str, str]
    role: str
    permissions: frozenset[str]


def create_app(ledger: Ledger, *, resolve: Callable[[str], Session | None],
               record_access: Callable[[dict], None]) -> FastAPI:
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    no_store = {"Cache-Control": "no-store"}

    def require(permission: str):
        def authorize(request: Request, response: Response, environment: str, account_id: str):
            values = request.headers.getlist("authorization")
            session = None
            if len(values) == 1:
                scheme, _, token = values[0].partition(" ")
                if (scheme.lower() == "bearer" and token and token.isascii()
                        and token.isprintable() and " " not in token and "," not in token):
                    session = resolve(token)
            roles = {"AUDITOR"} if permission == "audit:read" else {"AUDITOR", "VIEWER"}
            allowed = (
                session is not None and session.role in roles
                and session.scope == SCOPE == (environment, account_id)
                and permission in session.permissions and not request.query_params
            )
            record_access({
                "request_id": str(uuid4()),
                "time": datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z"),
                "action": permission, "result": "AUTHORIZED" if allowed else "FORBIDDEN",
                "role": session.role if allowed else None, "scope": SCOPE if allowed else None,
            })
            if not allowed:
                # HTTPException builds a separate response from the injected one.
                headers = no_store if permission == "account:read" else None
                raise HTTPException(403, "FORBIDDEN", headers=headers)
            response.headers.update(no_store)

        return authorize

    prefix = "/v1/{environment}/accounts/{account_id}"

    @app.get(prefix, dependencies=[Depends(require("account:read"))])
    def account():
        try:
            return ledger.account()
        except HistoryError:
            raise HTTPException(503, "HOLD", headers=no_store) from None

    @app.get(prefix + "/audit", dependencies=[Depends(require("audit:read"))])
    def audit():
        try:
            return ledger.audit()
        except HistoryError:
            raise HTTPException(503, "HOLD") from None

    return app
