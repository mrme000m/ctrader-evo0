"""Pluggable token store backends for cTrader account credentials.

Backends
--------
* ``json`` — plaintext JSON file (default, development)
* ``encrypted_json`` — AES-GCM encrypted JSON via Fernet (production-lite)
* ``sqlite`` — SQLite database (single-file, structured)

Pick a backend by setting ``CTRADER_TOKEN_STORE_TYPE`` in your environment or
``.env`` file.  ``encrypted_json`` requires ``CTRADER_TOKEN_ENCRYPTION_KEY``.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import sqlite3
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


# ── Encryption helpers ───────────────────────────────────────────────────────

try:
    from cryptography.fernet import Fernet, InvalidToken

    def _derive_fernet(secret: str) -> Fernet:
        """Derive a Fernet key from any UTF-8 string."""
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
        return Fernet(key)

    _HAS_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover
    _HAS_CRYPTOGRAPHY = False
    _derive_fernet = None  # type: ignore[assignment]


def _require_crypto() -> None:
    if not _HAS_CRYPTOGRAPHY:
        raise RuntimeError(
            "The 'cryptography' package is required for encrypted storage. "
            "Install it:  pip install cryptography"
        )


# ── Base abstract store ──────────────────────────────────────────────────────


class BaseTokenStore(ABC):
    """Interface for account-token persistence."""

    @abstractmethod
    def load(self) -> dict[str, Any]:
        """Return the full raw data dict (``{"version": int, "accounts": {...}}``)."""
        ...

    @abstractmethod
    def save(self, data: dict[str, Any]) -> None:
        ...

    # ── Convenience helpers implemented on top of load/save ──────────────────

    def get_account(self, account_id: str | int) -> dict[str, Any] | None:
        return self.load().get("accounts", {}).get(str(account_id))

    def list_accounts(self) -> list[dict[str, Any]]:
        data = self.load()
        result = []
        for account_id, meta in data.get("accounts", {}).items():
            result.append(
                {
                    "accountId": account_id,
                    "accountNumber": meta.get("accountNumber"),
                    "brokerName": meta.get("brokerName", meta.get("broker_name", "")),
                    "brokerTitle": meta.get("brokerTitle"),
                    "live": meta.get("live") if meta.get("live") is not None else meta.get("is_live"),
                    "traderLogin": meta.get("traderLogin", meta.get("trader_login")),
                    "userId": meta.get("userId"),
                    "depositCurrency": meta.get("depositCurrency"),
                    "leverage": meta.get("leverage"),
                    "accountStatus": meta.get("accountStatus"),
                    "traderAccountType": meta.get("traderAccountType"),
                    "moneyDigits": meta.get("moneyDigits"),
                    "swapFree": meta.get("swapFree"),
                    "expires_at": meta.get("expires_at", 0),
                    "added_at": meta.get("added_at", 0),
                    "is_expired": time.time() >= meta.get("expires_at", 0),
                }
            )
        result.sort(key=lambda x: x["added_at"], reverse=True)
        return result

    def upsert_account(
        self,
        account_id: str | int,
        access_token: str,
        refresh_token: str,
        expires_at: float,
        **kwargs: Any,
    ) -> None:
        data = self.load()
        accounts = data.setdefault("accounts", {})
        key = str(account_id)
        old = accounts.get(key, {})

        entry: dict[str, Any] = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at if expires_at else old.get("expires_at", 0),
            "added_at": old.get("added_at") or int(time.time()),
        }
        for k, v in kwargs.items():
            entry[k] = v if v is not None else old.get(k)

        entry.setdefault("broker_name", entry.get("brokerName", ""))
        entry.setdefault("is_live", entry.get("live"))
        entry.setdefault("trader_login", entry.get("traderLogin"))

        accounts[key] = entry
        self.save(data)
        logger.info("Account saved: %s", key)

    def remove_account(self, account_id: str | int) -> bool:
        data = self.load()
        key = str(account_id)
        if key in data.get("accounts", {}):
            del data["accounts"][key]
            self.save(data)
            logger.info("Account removed: %s", key)
            return True
        return False

    def sync_refreshed_token(
        self,
        old_access_token: str,
        new_access_token: str,
        new_refresh_token: str,
        new_expires_at: float,
    ) -> int:
        data = self.load()
        updated = 0
        for meta in data.get("accounts", {}).values():
            if meta.get("access_token") == old_access_token:
                meta["access_token"] = new_access_token
                meta["refresh_token"] = new_refresh_token
                meta["expires_at"] = new_expires_at
                updated += 1
        if updated:
            self.save(data)
            logger.info("Synced refreshed token to %d account(s)", updated)
        return updated

    @staticmethod
    def _migrate(data: dict[str, Any]) -> dict[str, Any]:
        if data.get("version") == 2:
            return data
        if "access_token" in data:
            legacy = data.copy()
            return {
                "version": 2,
                "accounts": {
                    "legacy": {
                        "access_token": legacy.get("access_token", ""),
                        "refresh_token": legacy.get("refresh_token", ""),
                        "expires_at": legacy.get("expires_at", 0),
                        "added_at": int(time.time()),
                        "broker_name": "Legacy (reconnect to update)",
                        "is_live": None,
                    }
                },
            }
        return {"version": 2, "accounts": {}}


# ── Plain JSON store ─────────────────────────────────────────────────────────


class JsonTokenStore(BaseTokenStore):
    """Plaintext JSON file."""

    def __init__(self, path: str | Path = "tokens.json"):
        self._path = Path(path)

    def load(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"version": 2, "accounts": {}}
        try:
            return self._migrate(json.loads(self._path.read_text()))
        except Exception:
            logger.warning("Failed to load %s — starting fresh", self._path)
            return {"version": 2, "accounts": {}}

    def save(self, data: dict[str, Any]) -> None:
        data.setdefault("version", 2)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(data, indent=2))


# ── Encrypted JSON store ─────────────────────────────────────────────────────


class EncryptedJsonTokenStore(BaseTokenStore):
    """Fernet-encrypted JSON file.

    The entire JSON blob is encrypted as one payload, so even metadata is not
    visible at rest.  The key is derived from a user-supplied string via
    SHA-256 so any passphrase works.
    """

    def __init__(self, path: str | Path, encryption_key: str):
        _require_crypto()
        self._path = Path(path)
        self._fernet = _derive_fernet(encryption_key)  # type: ignore[arg-type]

    def load(self) -> dict[str, Any]:
        if not self._path.exists():
            return {"version": 2, "accounts": {}}
        try:
            ciphertext = self._path.read_bytes()
            plaintext = self._fernet.decrypt(ciphertext).decode()
            return self._migrate(json.loads(plaintext))
        except InvalidToken:  # type: ignore[misc]
            logger.error("Failed to decrypt %s — wrong encryption key?", self._path)
            raise RuntimeError("Token store decryption failed — check CTRADER_TOKEN_ENCRYPTION_KEY")
        except Exception as exc:
            logger.warning("Failed to load %s: %s — starting fresh", self._path, exc)
            return {"version": 2, "accounts": {}}

    def save(self, data: dict[str, Any]) -> None:
        data.setdefault("version", 2)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        plaintext = json.dumps(data, indent=2).encode()
        self._path.write_bytes(self._fernet.encrypt(plaintext))


# ── SQLite store ─────────────────────────────────────────────────────────────


class SqliteTokenStore(BaseTokenStore):
    """SQLite-backed store.

    A single table holds one row per account with dedicated columns for tokens
    and a JSON blob for metadata.  This is the most structured option and is
    handy when you want to query accounts with SQL or share the file with
    other tools.
    """

    _SCHEMA = """
    CREATE TABLE IF NOT EXISTS accounts (
        account_id      TEXT PRIMARY KEY,
        access_token    TEXT NOT NULL,
        refresh_token   TEXT NOT NULL,
        expires_at      REAL NOT NULL,
        added_at        REAL NOT NULL DEFAULT (unixepoch()),
        data            TEXT NOT NULL DEFAULT '{}'
    );
    CREATE INDEX IF NOT EXISTS idx_accounts_expires ON accounts(expires_at);
    """

    def __init__(self, path: str | Path = "tokens.db"):
        self._path = Path(path)
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self._path)) as conn:
            conn.executescript(self._SCHEMA)

    def load(self) -> dict[str, Any]:
        try:
            with sqlite3.connect(str(self._path)) as conn:
                conn.row_factory = sqlite3.Row
                rows = conn.execute("SELECT * FROM accounts").fetchall()
                accounts = {}
                for row in rows:
                    meta = json.loads(row["data"])
                    meta.update(
                        {
                            "access_token": row["access_token"],
                            "refresh_token": row["refresh_token"],
                            "expires_at": row["expires_at"],
                            "added_at": row["added_at"],
                        }
                    )
                    accounts[row["account_id"]] = meta
                return {"version": 2, "accounts": accounts}
        except Exception as exc:
            logger.warning("SQLite load failed: %s — starting fresh", exc)
            return {"version": 2, "accounts": {}}

    def save(self, data: dict[str, Any]) -> None:
        # SQLite is row-oriented; we upsert per account instead of overwriting
        # the whole file.  This method is kept for interface compatibility but
        # individual upserts are preferred.
        accounts = data.get("accounts", {})
        with sqlite3.connect(str(self._path)) as conn:
            for account_id, meta in accounts.items():
                self._upsert_cursor(conn, account_id, meta)

    def _upsert_cursor(self, conn: sqlite3.Connection, account_id: str, meta: dict[str, Any]) -> None:
        access_token = meta.get("access_token", "")
        refresh_token = meta.get("refresh_token", "")
        expires_at = meta.get("expires_at", 0)
        added_at = meta.get("added_at", int(time.time()))
        # Strip token fields from the JSON blob to avoid duplication.
        data_dict = {
            k: v
            for k, v in meta.items()
            if k not in ("access_token", "refresh_token", "expires_at", "added_at")
        }
        conn.execute(
            """
            INSERT INTO accounts (account_id, access_token, refresh_token, expires_at, added_at, data)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(account_id) DO UPDATE SET
                access_token=excluded.access_token,
                refresh_token=excluded.refresh_token,
                expires_at=excluded.expires_at,
                added_at=excluded.added_at,
                data=excluded.data
            """,
            (account_id, access_token, refresh_token, expires_at, added_at, json.dumps(data_dict)),
        )

    # Override to use native upsert for better concurrency.
    def upsert_account(
        self,
        account_id: str | int,
        access_token: str,
        refresh_token: str,
        expires_at: float,
        **kwargs: Any,
    ) -> None:
        key = str(account_id)
        old = self.get_account(key) or {}
        entry: dict[str, Any] = {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at if expires_at else old.get("expires_at", 0),
            "added_at": old.get("added_at") or int(time.time()),
        }
        for k, v in kwargs.items():
            entry[k] = v if v is not None else old.get(k)
        entry.setdefault("broker_name", entry.get("brokerName", ""))
        entry.setdefault("is_live", entry.get("live"))
        entry.setdefault("trader_login", entry.get("traderLogin"))
        with sqlite3.connect(str(self._path)) as conn:
            self._upsert_cursor(conn, key, entry)
        logger.info("Account saved: %s", key)

    def remove_account(self, account_id: str | int) -> bool:
        key = str(account_id)
        with sqlite3.connect(str(self._path)) as conn:
            cur = conn.execute("DELETE FROM accounts WHERE account_id = ?", (key,))
            if cur.rowcount:
                logger.info("Account removed: %s", key)
                return True
        return False


# ── Factory ──────────────────────────────────────────────────────────────────


def make_token_store(
    store_type: str | None = None,
    path: str | Path | None = None,
    encryption_key: str | None = None,
) -> BaseTokenStore:
    """Create a token store from env/convenience settings.

    Parameters
    ----------
    store_type:
        ``"json"``, ``"encrypted_json"``, or ``"sqlite"``.
        Falls back to ``CTRADER_TOKEN_STORE_TYPE`` env var, then ``"json"``.
    path:
        File path. Falls back to ``CTRADER_TOKEN_STORE_PATH`` env var, then
        ``"tokens.json"`` (or ``"tokens.db"`` for SQLite).
    encryption_key:
        Required when ``store_type == "encrypted_json"``. Falls back to
        ``CTRADER_TOKEN_ENCRYPTION_KEY`` env var.
    """
    import os

    st = (store_type or os.getenv("CTRADER_TOKEN_STORE_TYPE", "json")).lower().strip()
    default_path = "tokens.db" if st == "sqlite" else "tokens.json"
    p = Path(path or os.getenv("CTRADER_TOKEN_STORE_PATH", default_path))

    if st == "json":
        return JsonTokenStore(p)

    if st == "encrypted_json":
        key = encryption_key or os.getenv("CTRADER_TOKEN_ENCRYPTION_KEY")
        if not key:
            raise RuntimeError(
                "encrypted_json store requires CTRADER_TOKEN_ENCRYPTION_KEY "
                "(or pass encryption_key=)"
            )
        return EncryptedJsonTokenStore(p, key)

    if st == "sqlite":
        return SqliteTokenStore(p)

    raise ValueError(f"Unknown token store type: {st}")
