"""Auth layer — optional extension for user identity, account linking, and encrypted token vault.

This sub-package is an incremental optional extension of the core package.
Install the local backend with::

    pip install ctrader-openapi[auth]

Or the Appwrite-backed cloud backend with::

    pip install ctrader-openapi[appwrite]


Quick start (local mode)::

    from ctrader_openapi.auth import AuthenticatedHub

    hub = AuthenticatedHub(client_id="...", client_secret="...")
    identity, token = await hub.login("user@example.com", "password")
    await hub.link_account(identity.user_id, 45020829, live=False)
    await hub.use_all_accounts(identity.user_id)
    await hub.connect_all()

Quick start (Appwrite mode)::

    export CTRADER_AUTH_MODE=appwrite
    export CTRADER_APPWRITE_ENDPOINT=https://cloud.appwrite.io/v1
    export CTRADER_APPWRITE_PROJECT_ID=...
    export CTRADER_APPWRITE_API_KEY=...
    export CTRADER_APPWRITE_DATABASE_ID=...

    from ctrader_openapi.auth import AuthenticatedHub
    hub = AuthenticatedHub(client_id="...", client_secret="...")
    # register/login handled by Appwrite Auth
    identity, token = await hub.login("user@example.com", "password")
"""

from __future__ import annotations

from ctrader_openapi.auth.common import (
    AccountPreference,
    AuthBackend,
    ConfigStore,
    LinkedAccount,
    LinkStore,
    StateStore,
    UserConfig,
    UserIdentity,
)
from ctrader_openapi.auth.exceptions import (
    AccountLinkError,
    AuthenticationFailed,
    AuthError,
    BackendUnavailable,
    ConfigError,
    NotAuthenticated,
    TokenVaultError,
)
from ctrader_openapi.auth.hub import AuthenticatedHub
from ctrader_openapi.auth.middleware import auth_middleware
from ctrader_openapi.auth.registry import create_backends
from ctrader_openapi.auth.vault import LocalTokenVault

__all__ = [
    "AuthenticatedHub",
    "auth_middleware",
    "create_backends",
    "LocalTokenVault",
    "AuthBackend",
    "LinkStore",
    "ConfigStore",
    "StateStore",
    "UserIdentity",
    "LinkedAccount",
    "UserConfig",
    "AccountPreference",
    "AuthError",
    "AuthenticationFailed",
    "TokenVaultError",
    "AccountLinkError",
    "BackendUnavailable",
    "NotAuthenticated",
    "ConfigError",
]
