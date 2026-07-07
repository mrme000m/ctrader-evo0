"""Auth backends — concrete implementations of the auth-layer ABCs."""

from __future__ import annotations

from ctrader_openapi.auth.backends.local_backend import (
    LocalAuthBackend,
    LocalConfigStore,
    LocalLinkStore,
    LocalStateStore,
)

try:
    from ctrader_openapi.auth.backends.appwrite_backend import (
        AppwriteAuthBackend,
        AppwriteConfigStore,
        AppwriteLinkStore,
        AppwriteStateStore,
    )

    _APPWRITE_AVAILABLE = True
except ImportError:
    _APPWRITE_AVAILABLE = False
    AppwriteAuthBackend = None  # type: ignore[assignment, misc]
    AppwriteLinkStore = None  # type: ignore[assignment, misc]
    AppwriteConfigStore = None  # type: ignore[assignment, misc]
    AppwriteStateStore = None  # type: ignore[assignment, misc]

__all__ = [
    "LocalAuthBackend",
    "LocalLinkStore",
    "LocalConfigStore",
    "LocalStateStore",
    "AppwriteAuthBackend",
    "AppwriteLinkStore",
    "AppwriteConfigStore",
    "AppwriteStateStore",
    "_APPWRITE_AVAILABLE",
]
