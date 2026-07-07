"""Backend registry — auto-detect and instantiate auth backends.

Mode selection
--------------

Set ``CTRADER_AUTH_MODE=local`` or ``CTRADER_AUTH_MODE=appwrite`` in the
environment.  When omitted it falls back to ``"local"``.

Local mode
    ``LocalAuthBackend`` + ``LocalLinkStore`` + ``LocalConfigStore`` +
    ``LocalStateStore``.  All share one ``auth.db`` SQLite file.

Appwrite mode
    ``AppwriteAuthBackend`` + ``AppwriteLinkStore`` + ``AppwriteConfigStore`` +
    ``AppwriteStateStore``.  All share one configured ``appwrite.Client``.

Required env vars for Appwrite mode
    ``CTRADER_APPWRITE_ENDPOINT``, ``CTRADER_APPWRITE_PROJECT_ID``,
    ``CTRADER_APPWRITE_API_KEY``, ``CTRADER_APPWRITE_DATABASE_ID``.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from ctrader_openapi.auth.common import AuthBackend, ConfigStore, LinkStore, StateStore
from ctrader_openapi.auth.vault import LocalTokenVault

logger = logging.getLogger(__name__)


def create_backends(
    mode: str | None = None,
    vault: LocalTokenVault | None = None,
    **overrides: Any,
) -> tuple[AuthBackend, LinkStore, ConfigStore, StateStore, LocalTokenVault]:
    """Create the complete set of auth backends for the configured mode.

    Parameters
    ----------
    mode:
        ``"local"`` or ``"appwrite"``. Falls back to ``CTRADER_AUTH_MODE`` env
        var, then ``"local"``.
    vault:
        Pre-configured :class:`LocalTokenVault`. Created automatically when
        omitted (reads ``CTRADER_VAULT_PATH`` / ``CTRADER_VAULT_SECRET``).
    **overrides:
        Override any backend constructor parameter.  Prefixed keys map to
        specific backends (e.g. ``db_path`` → local, ``database_id`` → appwrite).

    Returns
    -------
    tuple
        ``(auth, links, config, state, vault)``
    """
    mode = (mode or os.getenv("CTRADER_AUTH_MODE") or "local").lower().strip()
    vault = vault or LocalTokenVault()

    if mode == "local":
        return _create_local(overrides, vault)
    if mode == "appwrite":
        return _create_appwrite(overrides, vault)

    supported = ("local", "appwrite")
    raise ValueError(f"Unknown CTRADER_AUTH_MODE '{mode}'. Choose from {supported}")


def _create_local(
    overrides: dict[str, Any],
    vault: LocalTokenVault,
) -> tuple[AuthBackend, LinkStore, ConfigStore, StateStore, LocalTokenVault]:
    from ctrader_openapi.auth.backends.local_backend import (
        LocalAuthBackend,
        LocalConfigStore,
        LocalLinkStore,
        LocalStateStore,
    )

    db_path = overrides.get("db_path", "auth.db")
    auth = LocalAuthBackend(db_path=db_path)
    links = LocalLinkStore(db_path=db_path)
    config = LocalConfigStore(db_path=db_path)
    state = LocalStateStore(db_path=db_path)
    logger.info("Auth layer: LOCAL mode (auth.db=%s)", db_path)
    return auth, links, config, state, vault


def _create_appwrite(
    overrides: dict[str, Any],
    vault: LocalTokenVault,
) -> tuple[AuthBackend, LinkStore, ConfigStore, StateStore, LocalTokenVault]:
    from ctrader_openapi.auth.backends.appwrite_backend import (
        AppwriteAuthBackend,
        AppwriteConfigStore,
        AppwriteLinkStore,
        AppwriteStateStore,
    )

    try:
        from appwrite.client import Client
    except ImportError as exc:
        raise RuntimeError(
            "Appwrite mode requires 'pip install appwrite'. "
            "Or set CTRADER_AUTH_MODE=local."
        ) from exc

    endpoint = overrides.get("endpoint") or os.environ["CTRADER_APPWRITE_ENDPOINT"]
    project_id = overrides.get("project_id") or os.environ["CTRADER_APPWRITE_PROJECT_ID"]
    api_key = overrides.get("api_key") or os.environ.get("CTRADER_APPWRITE_API_KEY", "")
    database_id = overrides.get("database_id") or os.environ["CTRADER_APPWRITE_DATABASE_ID"]

    client = Client()  # type: ignore[call-arg]
    client.set_endpoint(endpoint)
    client.set_project(project_id)
    if api_key:
        client.set_key(api_key)

    auth = AppwriteAuthBackend(client, project_id=project_id)
    links = AppwriteLinkStore(client, database_id=database_id)
    config = AppwriteConfigStore(client, database_id=database_id)
    state = AppwriteStateStore(client, database_id=database_id)
    logger.info("Auth layer: APPWRITE mode (project=%s)", project_id)
    return auth, links, config, state, vault
