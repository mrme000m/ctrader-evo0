"""Reusable server components for cTrader Open API applications.

Sub-modules
-----------
- :mod:`ctrader_openapi.server.accounts`   multi-account OAuth token store
- :mod:`ctrader_openapi.server.rest`       REST route handlers
- :mod:`ctrader_openapi.server.gateway`    WebSocket event gateway
- :mod:`ctrader_openapi.server.app`        aiohttp application factory
- :mod:`ctrader_openapi.server.config`     server configuration helpers
- :mod:`ctrader_openapi.server.cli`        command-line entry point
- :mod:`ctrader_openapi.server.token_store` pluggable token backends
"""

from __future__ import annotations

from ctrader_openapi.server.accounts import AccountStore
from ctrader_openapi.server.app import create_app
from ctrader_openapi.server.config import ServerConfig
from ctrader_openapi.server.gateway import EventGateway
from ctrader_openapi.server.token_store import (
    BaseTokenStore,
    EncryptedJsonTokenStore,
    JsonTokenStore,
    SqliteTokenStore,
    make_token_store,
)

__all__ = [
    "AccountStore",
    "create_app",
    "EventGateway",
    "ServerConfig",
    "BaseTokenStore",
    "JsonTokenStore",
    "EncryptedJsonTokenStore",
    "SqliteTokenStore",
    "make_token_store",
]
