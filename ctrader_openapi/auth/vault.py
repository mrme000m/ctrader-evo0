"""Encrypted local SQLite vault for cTrader OAuth tokens.

Tokens are **never** stored in Appwrite or any cloud service. They live
exclusively in this local AES-GCM-256 encrypted SQLite database. Each
user's encryption key is derived via PBKDF2 from ``user_id + machine_secret``.

Schema (one table)::

    CREATE TABLE tokens (
        user_id     TEXT NOT NULL,
        account_id  INTEGER NOT NULL,
        access_token TEXT NOT NULL,
        refresh_token TEXT NOT NULL,
        expires_at   REAL NOT NULL,
        data         TEXT NOT NULL DEFAULT '{}',
        PRIMARY KEY (user_id, account_id)
    );
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from pathlib import Path
from typing import Any

from ctrader_openapi.auth.exceptions import TokenVaultError

try:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM as _AESGCM

    _HAS_CRYPTOGRAPHY = True
except ImportError:  # pragma: no cover
    _HAS_CRYPTOGRAPHY = False
    _AESGCM = None  # type: ignore[assignment, misc]

logger = logging.getLogger(__name__)

_DEFAULT_VAULT_DIR = Path.home() / ".ctrader"
_DEFAULT_VAULT_PATH = _DEFAULT_VAULT_DIR / "vault.db"
_PBKDF2_ITERATIONS = 600_000
_SALT_PREFIX = b"ctrader_vault_v1:"
_NONCE_BYTES = 12


def _derive_key(user_id: str, machine_secret: str) -> bytes:
    """Derive a 32-byte AES-256 key from user identity + a machine secret."""
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_SALT_PREFIX + user_id.encode(),
        iterations=_PBKDF2_ITERATIONS,
        backend=default_backend(),
    )
    return kdf.derive(machine_secret.encode())


def _require_crypto() -> None:
    if not _HAS_CRYPTOGRAPHY:
        raise RuntimeError(
            "The 'cryptography' package is required for the token vault. "
            "Install it:  pip install cryptography"
        )


_SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    user_id       TEXT NOT NULL,
    account_id    INTEGER NOT NULL,
    access_token  TEXT NOT NULL,
    refresh_token TEXT NOT NULL,
    expires_at    REAL NOT NULL DEFAULT 0,
    data          TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_id, account_id)
);
CREATE INDEX IF NOT EXISTS idx_tokens_user ON tokens(user_id);
CREATE INDEX IF NOT EXISTS idx_tokens_expires ON tokens(expires_at);
"""


class LocalTokenVault:
    """AES-GCM-256 encrypted local SQLite store for cTrader tokens.

    Parameters
    ----------
    vault_path:
        Path to the SQLite database file. Defaults to ``~/.ctrader/vault.db``.
    machine_secret:
        Secret used to derive per-user encryption keys. Falls back to
        ``CTRADER_VAULT_SECRET`` env var, then a deterministic machine
        fingerprint when omitted.
    """

    def __init__(
        self,
        vault_path: str | Path | None = None,
        machine_secret: str | None = None,
    ):
        _require_crypto()
        path_str: str | Path = vault_path or os.getenv("CTRADER_VAULT_PATH") or _DEFAULT_VAULT_PATH
        self._path = Path(path_str)
        self._machine_secret = machine_secret or os.getenv(
            "CTRADER_VAULT_SECRET", ""
        ) or _default_machine_secret()
        self._ensure_schema()
        logger.debug("Token vault ready at %s", self._path)

    # ── Public API ────────────────────────────────────────────────────────────

    def store_token(
        self,
        user_id: str,
        account_id: int,
        access_token: str,
        refresh_token: str,
        expires_at: float = 0.0,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Encrypt and persist a token pair."""
        key = _derive_key(user_id, self._machine_secret)
        enc_access = _encrypt(key, access_token.encode())
        enc_refresh = _encrypt(key, refresh_token.encode())
        data = json.dumps(meta or {})

        with sqlite3.connect(str(self._path)) as conn:
            conn.execute(
                """
                INSERT INTO tokens (user_id, account_id, access_token, refresh_token, expires_at, data)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, account_id) DO UPDATE SET
                    access_token=excluded.access_token,
                    refresh_token=excluded.refresh_token,
                    expires_at=excluded.expires_at,
                    data=excluded.data
                """,
                (user_id, account_id, enc_access, enc_refresh, expires_at, data),
            )
        logger.debug("Stored token for user=%s account=%d", user_id, account_id)

    def load_token(
        self, user_id: str, account_id: int
    ) -> dict[str, Any] | None:
        """Decrypt and return the token pair (or ``None``)."""
        key = _derive_key(user_id, self._machine_secret)
        with sqlite3.connect(str(self._path)) as conn:
            row = conn.execute(
                "SELECT access_token, refresh_token, expires_at, data FROM tokens "
                "WHERE user_id=? AND account_id=?",
                (user_id, account_id),
            ).fetchone()

        if row is None:
            return None

        try:
            access = _decrypt(key, row[0]).decode()
            refresh = _decrypt(key, row[1]).decode()
        except TokenVaultError:
            logger.error("Decryption failed for user=%s account=%d", user_id, account_id)
            return None

        meta = json.loads(row[3]) if row[3] else {}
        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": row[2],
            **meta,
        }

    def list_tokens(self, user_id: str) -> list[dict[str, Any]]:
        """Return metadata for every stored token (no decryption)."""
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT account_id, expires_at, data FROM tokens WHERE user_id=?",
                (user_id,),
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            meta = json.loads(row["data"]) if row["data"] else {}
            meta["account_id"] = row["account_id"]
            meta["expires_at"] = row["expires_at"]
            result.append(meta)
        return result

    def delete_token(self, user_id: str, account_id: int) -> bool:
        """Remove an encrypted token. Returns ``True`` if it existed."""
        with sqlite3.connect(str(self._path)) as conn:
            cur = conn.execute(
                "DELETE FROM tokens WHERE user_id=? AND account_id=?",
                (user_id, account_id),
            )
            deleted = cur.rowcount > 0
            if deleted:
                logger.debug("Deleted token for user=%s account=%d", user_id, account_id)
            return deleted

    def list_all_tokens(self) -> list[dict[str, Any]]:
        """Return ``(user_id, account_id, expires_at)`` for every stored token.

        No decryption is performed — call :meth:`load_token` to retrieve the
        actual token pair for a specific entry.
        """
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT user_id, account_id, expires_at, data FROM tokens"
            ).fetchall()
        result: list[dict[str, Any]] = []
        for row in rows:
            meta = json.loads(row["data"]) if row["data"] else {}
            meta["user_id"] = row["user_id"]
            meta["account_id"] = row["account_id"]
            meta["expires_at"] = row["expires_at"]
            result.append(meta)
        return result

    def count_tokens(self, user_id: str) -> int:
        """Number of stored tokens for a user (fast, no decryption)."""
        with sqlite3.connect(str(self._path)) as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM tokens WHERE user_id=?", (user_id,)
            ).fetchone()
            return row[0] if row else 0

    def close(self) -> None:
        """No-op — SQLite connections are short-lived."""
        pass

    # ── Internal ──────────────────────────────────────────────────────────────

    def _ensure_schema(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self._path)) as conn:
            conn.executescript(_SCHEMA)

    def __repr__(self) -> str:
        return f"LocalTokenVault(path={self._path})"


# ── Helpers ───────────────────────────────────────────────────────────────────


def _encrypt(key: bytes, plaintext: bytes) -> str:
    aes = _AESGCM(key)  # type: ignore[misc]
    nonce = os.urandom(_NONCE_BYTES)
    ciphertext = aes.encrypt(nonce, plaintext, None)
    return (nonce + ciphertext).hex()


def _decrypt(key: bytes, hex_ciphertext: str) -> bytes:
    aes = _AESGCM(key)  # type: ignore[misc]
    try:
        raw = bytes.fromhex(hex_ciphertext)
    except ValueError as exc:
        raise TokenVaultError(f"Invalid hex ciphertext: {exc}") from exc
    if len(raw) < _NONCE_BYTES:
        raise TokenVaultError("Ciphertext too short for nonce")
    nonce, ciphertext = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
    try:
        return aes.decrypt(nonce, ciphertext, None)
    except Exception as exc:
        raise TokenVaultError(f"Decryption failed: {exc}") from exc


def _default_machine_secret() -> str:
    parts = [
        os.uname().nodename if hasattr(os, "uname") else os.environ.get("COMPUTERNAME", ""),
        os.environ.get("HOME", ""),
    ]
    return hashlib.sha256("|".join(parts).encode()).hexdigest()
