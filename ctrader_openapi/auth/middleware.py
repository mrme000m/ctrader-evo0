"""aiohttp middleware for Bearer / JWT authentication.

Place this middleware in the aiohttp middleware chain so every request
is checked for a valid session token before it reaches route handlers.

Usage (in :func:`~ctrader_openapi.server.app.create_app`)::

    from ctrader_openapi.auth.middleware import auth_middleware
    app = web.Application(middlewares=[auth_middleware(hub)])

Authenticated requests get ``request["user_id"]`` set so downstream
handlers can scope data to the current user.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from ctrader_openapi.auth.hub import AuthenticatedHub

logger = logging.getLogger(__name__)

_EXEMPT_PATHS = frozenset(
    {
        "/health",
        "/metrics",
        "/api/connect",
        "/api/auth/register",
        "/api/auth/login",
        "/callback",
    }
)
_EXEMPT_PREFIXES = frozenset({"/static/", "/favicon.ico", "/account/"})
_AUTH_HEADER = "Authorization"


def auth_middleware(
    hub: AuthenticatedHub,
) -> Callable[[web.Request, Callable[[web.Request], Awaitable[web.StreamResponse]]], Awaitable[web.StreamResponse]]:
    """Return an aiohttp middleware factory that injects ``request["user_id"]``.

    All paths not in the exemption set must carry a valid Bearer token.
    Unauthenticated requests receive ``HTTP 401``.

    Parameters
    ----------
    hub:
        An initialized :class:`~ctrader_openapi.auth.hub.AuthenticatedHub`.
        The middleware calls ``hub.validate_token()``.

    Returns
    -------
    Callable
        An aiohttp middleware factory suitable for ``middlewares=[...]``.
    """

    @web.middleware
    async def _middleware(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        path = request.path
        if _is_exempt(path):
            return await handler(request)

        token = _extract_token(request)
        if token is None:
            return web.json_response(
                {"error": "Missing Authorization header"},
                status=401,
                headers={"WWW-Authenticate": 'Bearer realm="ctrader"'},
            )

        identity = await hub.validate_token(token)
        if identity is None:
            return web.json_response({"error": "Invalid or expired token"}, status=401)

        request["user_id"] = identity.user_id
        request["user_email"] = identity.email
        request["user_name"] = identity.name

        try:
            return await handler(request)
        except web.HTTPException:
            raise
        except Exception:
            logger.exception("Unhandled error in %s %s", request.method, request.path)
            return web.json_response({"error": "Internal server error"}, status=500)

    return _middleware


def _is_exempt(path: str) -> bool:
    if path == "/":
        return True
    if path in _EXEMPT_PATHS:
        return True
    return any(path.startswith(prefix) for prefix in _EXEMPT_PREFIXES)


def _extract_token(request: web.Request) -> str | None:
    header = request.headers.get(_AUTH_HEADER, "")
    if header.lower().startswith("bearer "):
        return header[7:].strip()
    token = request.query.get("token")
    if token:
        return token
    return None
