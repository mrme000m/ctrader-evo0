"""Multi-account OAuth token store with pluggable backends.

Backends are selected automatically from environment variables or passed
explicitly.  See :mod:`ctrader_openapi.server.token_store` for backend
implementations.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from ctrader_openapi.server.token_store import (
    BaseTokenStore,
    JsonTokenStore,
    make_token_store,
)

logger = logging.getLogger(__name__)


class AccountStore(BaseTokenStore):
    """Multi-account token store that delegates to a configurable backend.

    By default the backend is chosen from ``CTRADER_TOKEN_STORE_TYPE``:

    * ``json`` (default) — plaintext JSON file.
    * ``encrypted_json`` — Fernet-encrypted JSON (needs ``CTRADER_TOKEN_ENCRYPTION_KEY``).
    * ``sqlite`` — SQLite database.

    Parameters
    ----------
    path:
        File path for the store. Falls back to ``CTRADER_TOKEN_STORE_PATH`` env var.
    store:
        Optional explicit backend instance (overrides auto-selection).
    """

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        store: BaseTokenStore | None = None,
    ):
        if store is not None:
            self._store = store
        else:
            self._store = make_token_store(path=path)

    # ── Delegate everything to the chosen backend ────────────────────────────

    def load(self) -> dict[str, Any]:
        return self._store.load()

    def save(self, data: dict[str, Any]) -> None:
        self._store.save(data)

    def get_account(self, account_id: str | int) -> dict[str, Any] | None:
        return self._store.get_account(account_id)

    def list_accounts(self) -> list[dict[str, Any]]:
        return self._store.list_accounts()

    def upsert_account(
        self,
        account_id: str | int,
        access_token: str,
        refresh_token: str,
        expires_at: float,
        **kwargs: Any,
    ) -> None:
        self._store.upsert_account(
            account_id, access_token, refresh_token, expires_at, **kwargs
        )

    def remove_account(self, account_id: str | int) -> bool:
        return self._store.remove_account(account_id)

    def sync_refreshed_token(
        self,
        old_access_token: str,
        new_access_token: str,
        new_refresh_token: str,
        new_expires_at: float,
    ) -> int:
        return self._store.sync_refreshed_token(
            old_access_token, new_access_token, new_refresh_token, new_expires_at
        )


__all__ = ["AccountStore", "BaseTokenStore", "JsonTokenStore", "make_token_store"]
