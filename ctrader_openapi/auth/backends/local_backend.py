"""Local (self-hosted) auth backends using SQLite and bcrypt.

All four ABCs are backed by a single ``auth.db`` SQLite file.  No external
services are required — perfect for desktop and single-user deployments.

Tables
------

users
    ``user_id`` (TEXT PK), ``email`` (UNIQUE), ``password_hash`` (TEXT),
    ``name`` (TEXT), ``created_at`` (REAL)
linked_accounts
    ``user_id``, ``account_id``, ``is_live``, ``broker_name``,
    ``account_number``, ``label``, ``linked_at`` — PK(user_id, account_id)
user_config
    ``user_id`` (TEXT PK), ``default_environment``, ``preferred_currency``,
    ``settings_json`` (TEXT)
account_state
    ``user_id``, ``account_id`` — PK(user_id, account_id), plus
    ``favourite_symbols_json``, ``chart_layout``, ``notifications_enabled``,
    ``extra_json``
"""

from __future__ import annotations

import json
import logging
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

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
    AuthenticationFailed,
)

logger = logging.getLogger(__name__)

try:
    import bcrypt

    _HAS_BCRYPT = True
except ImportError:  # pragma: no cover
    _HAS_BCRYPT = False
    bcrypt = None  # type: ignore[assignment]

try:
    import jwt

    _HAS_PYJWT = True
except ImportError:  # pragma: no cover
    _HAS_PYJWT = False
    jwt = None  # type: ignore[assignment]


def _require_bcrypt() -> None:
    if not _HAS_BCRYPT:
        raise RuntimeError(
            "The 'bcrypt' package is required for local auth. "
            "Install it:  pip install bcrypt"
        )


def _require_pyjwt() -> None:
    if not _HAS_PYJWT:
        raise RuntimeError(
            "The 'PyJWT' package is required for local auth. "
            "Install it:  pip install PyJWT"
        )


# ── Schema ────────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    user_id       TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    name          TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL DEFAULT (unixepoch())
);

CREATE TABLE IF NOT EXISTS linked_accounts (
    user_id         TEXT NOT NULL,
    account_id      INTEGER NOT NULL,
    is_live         INTEGER NOT NULL DEFAULT 0,
    broker_name     TEXT NOT NULL DEFAULT '',
    account_number  INTEGER NOT NULL DEFAULT 0,
    label           TEXT NOT NULL DEFAULT '',
    linked_at       REAL NOT NULL DEFAULT (unixepoch()),
    PRIMARY KEY (user_id, account_id)
);

CREATE TABLE IF NOT EXISTS user_config (
    user_id              TEXT PRIMARY KEY,
    default_environment  TEXT NOT NULL DEFAULT 'demo',
    preferred_currency   TEXT NOT NULL DEFAULT 'USD',
    settings_json        TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS account_state (
    user_id                 TEXT NOT NULL,
    account_id              INTEGER NOT NULL,
    favourite_symbols_json  TEXT NOT NULL DEFAULT '[]',
    chart_layout            TEXT NOT NULL DEFAULT '',
    notifications_enabled   INTEGER NOT NULL DEFAULT 1,
    extra_json              TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_id, account_id)
);

CREATE INDEX IF NOT EXISTS idx_linked_user ON linked_accounts(user_id);
CREATE INDEX IF NOT EXISTS idx_linked_account ON linked_accounts(account_id);
CREATE INDEX IF NOT EXISTS idx_state_user ON account_state(user_id);
"""


# ── LocalAuthBackend ──────────────────────────────────────────────────────────


class LocalAuthBackend(AuthBackend):
    """Password-based authentication with bcrypt hashing and local JWT issuance.

    Sessions are signed JWTs.  The secret is derived from the database path
    so sessions survive server restarts but are scoped to one SQLite file.

    Parameters
    ----------
    db_path:
        Path to the auth SQLite database. Defaults to ``auth.db``.
    jwt_secret:
        Override the JWT signing secret. When omitted, a deterministic secret
        is derived from the db path — acceptable for single-machine deployments
        but should be overridden with ``CTRADER_JWT_SECRET`` in production.
    jwt_expiry_seconds:
        Session token lifetime. Default 15 minutes.
    """

    def __init__(
        self,
        db_path: str | Path = "auth.db",
        jwt_secret: str | None = None,
        jwt_expiry_seconds: int = 900,
    ):
        _require_bcrypt()
        _require_pyjwt()
        self._path = Path(db_path)
        self._jwt_secret = jwt_secret or _default_jwt_secret(self._path)
        self._jwt_expiry = jwt_expiry_seconds
        self._ensure_schema()

    # ── AuthBackend interface ─────────────────────────────────────────────────

    async def register(self, email: str, password: str, name: str = "") -> UserIdentity:
        user_id = uuid.uuid4().hex
        password_hash = bcrypt.hashpw(  # type: ignore[union-attr]
            password.encode(), bcrypt.gensalt()  # type: ignore[union-attr]
        ).decode()
        ts = time.time()
        try:
            with sqlite3.connect(str(self._path)) as conn:
                conn.execute(
                    "INSERT INTO users (user_id, email, password_hash, name, created_at) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (user_id, email.lower().strip(), password_hash, name, ts),
                )
        except sqlite3.IntegrityError as exc:
            raise AuthenticationFailed(f"Email already registered: {email}") from exc
        logger.info("Registered user %s (%s)", user_id, email)
        return UserIdentity(user_id=user_id, email=email.lower().strip(), name=name)

    async def login(self, email: str, password: str) -> tuple[UserIdentity, str]:
        row = self._get_user(email)
        if row is None:
            raise AuthenticationFailed("Invalid email or password")
        if not bcrypt.checkpw(password.encode(), row["password_hash"].encode()):  # type: ignore[union-attr]
            raise AuthenticationFailed("Invalid email or password")
        identity = UserIdentity(
            user_id=row["user_id"],
            email=row["email"],
            name=row["name"] or "",
        )
        token = self._make_jwt(identity)
        logger.info("User %s logged in", identity.user_id)
        return identity, token

    async def validate_token(self, token: str) -> UserIdentity | None:
        try:
            payload = jwt.decode(  # type: ignore[union-attr]
                token, self._jwt_secret, algorithms=["HS256"]
            )
        except Exception:
            return None
        user_id = payload.get("sub")
        if not user_id:
            return None
        row = self._get_user_by_id(user_id)
        if row is None:
            return None
        return UserIdentity(
            user_id=row["user_id"],
            email=row["email"],
            name=row["name"] or "",
        )

    async def logout(self, token: str) -> None:
        # Stateless JWT — logout is client-side (discard token).
        # A deny-list could be added here for immediate invalidation.
        pass

    async def delete_user(self, user_id: str) -> None:
        with sqlite3.connect(str(self._path)) as conn:
            conn.execute("DELETE FROM linked_accounts WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM user_config WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM account_state WHERE user_id=?", (user_id,))
            conn.execute("DELETE FROM users WHERE user_id=?", (user_id,))
        logger.info("Deleted user %s", user_id)

    # ── Internal ──────────────────────────────────────────────────────────────

    def _ensure_schema(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(str(self._path)) as conn:
            conn.executescript(_SCHEMA)

    def _get_user(self, email: str) -> dict[str, Any] | None:
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM users WHERE email=?", (email.lower().strip(),)
            ).fetchone()
            return dict(row) if row is not None else None

    def _get_user_by_id(self, user_id: str) -> dict[str, Any] | None:
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM users WHERE user_id=?", (user_id,)
            ).fetchone()
            return dict(row) if row is not None else None

    def _make_jwt(self, identity: UserIdentity) -> str:
        now = int(time.time())
        payload = {
            "sub": identity.user_id,
            "email": identity.email,
            "name": identity.name,
            "iat": now,
            "exp": now + self._jwt_expiry,
        }
        return jwt.encode(payload, self._jwt_secret, algorithm="HS256")  # type: ignore[union-attr]

    def __repr__(self) -> str:
        return f"LocalAuthBackend(path={self._path})"


# ── LocalLinkStore ────────────────────────────────────────────────────────────


class LocalLinkStore(LinkStore):
    """SQLite-backed cTrader account linking."""

    def __init__(self, db_path: str | Path = "auth.db"):
        self._path = Path(db_path)
        _ensure_tables(self._path)

    async def link_account(self, account: LinkedAccount) -> None:
        with sqlite3.connect(str(self._path)) as conn:
            conn.execute(
                """
                INSERT INTO linked_accounts
                    (user_id, account_id, is_live, broker_name, account_number, label, linked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, account_id) DO UPDATE SET
                    is_live=excluded.is_live,
                    broker_name=excluded.broker_name,
                    account_number=excluded.account_number,
                    label=excluded.label,
                    linked_at=excluded.linked_at
                """,
                (
                    account.user_id,
                    account.account_id,
                    1 if account.is_live else 0,
                    account.broker_name,
                    account.account_number,
                    account.label,
                    account.linked_at or time.time(),
                ),
            )

    async def unlink_account(self, user_id: str, account_id: int) -> bool:
        with sqlite3.connect(str(self._path)) as conn:
            cur = conn.execute(
                "DELETE FROM linked_accounts WHERE user_id=? AND account_id=?",
                (user_id, account_id),
            )
            return cur.rowcount > 0

    async def get_linked_accounts(self, user_id: str) -> list[LinkedAccount]:
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM linked_accounts WHERE user_id=?", (user_id,)
            ).fetchall()
        return [
            LinkedAccount(
                user_id=row["user_id"],
                account_id=row["account_id"],
                is_live=bool(row["is_live"]),
                broker_name=row["broker_name"],
                account_number=row["account_number"],
                label=row["label"],
                linked_at=row["linked_at"],
            )
            for row in rows
        ]

    async def get_owner(self, account_id: int) -> str | None:
        with sqlite3.connect(str(self._path)) as conn:
            row = conn.execute(
                "SELECT user_id FROM linked_accounts WHERE account_id=?",
                (account_id,),
            ).fetchone()
            return row[0] if row else None

    def __repr__(self) -> str:
        return f"LocalLinkStore(path={self._path})"


# ── LocalConfigStore ──────────────────────────────────────────────────────────


class LocalConfigStore(ConfigStore):
    """SQLite-backed user configuration."""

    def __init__(self, db_path: str | Path = "auth.db"):
        self._path = Path(db_path)
        _ensure_tables(self._path)

    async def get_config(self, user_id: str) -> UserConfig:
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM user_config WHERE user_id=?", (user_id,)
            ).fetchone()
        if row is None:
            return UserConfig(user_id=user_id)
        return UserConfig(
            user_id=row["user_id"],
            default_environment=row["default_environment"],
            preferred_currency=row["preferred_currency"],
            settings=json.loads(row["settings_json"]),
        )

    async def save_config(self, config: UserConfig) -> None:
        settings_json = json.dumps(config.settings)
        with sqlite3.connect(str(self._path)) as conn:
            conn.execute(
                """
                INSERT INTO user_config
                    (user_id, default_environment, preferred_currency, settings_json)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    default_environment=excluded.default_environment,
                    preferred_currency=excluded.preferred_currency,
                    settings_json=excluded.settings_json
                """,
                (
                    config.user_id,
                    config.default_environment,
                    config.preferred_currency,
                    settings_json,
                ),
            )

    def __repr__(self) -> str:
        return f"LocalConfigStore(path={self._path})"


# ── LocalStateStore ───────────────────────────────────────────────────────────


class LocalStateStore(StateStore):
    """SQLite-backed account-level preferences."""

    def __init__(self, db_path: str | Path = "auth.db"):
        self._path = Path(db_path)
        _ensure_tables(self._path)

    async def get_preference(self, user_id: str, account_id: int) -> AccountPreference:
        with sqlite3.connect(str(self._path)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT * FROM account_state WHERE user_id=? AND account_id=?",
                (user_id, account_id),
            ).fetchone()
        if row is None:
            return AccountPreference(user_id=user_id, account_id=account_id)
        return AccountPreference(
            user_id=row["user_id"],
            account_id=row["account_id"],
            favourite_symbols=json.loads(row["favourite_symbols_json"]),
            chart_layout=row["chart_layout"],
            notifications_enabled=bool(row["notifications_enabled"]),
            extra=json.loads(row["extra_json"]),
        )

    async def save_preference(self, pref: AccountPreference) -> None:
        fav_json = json.dumps(pref.favourite_symbols)
        extra_json = json.dumps(pref.extra)
        with sqlite3.connect(str(self._path)) as conn:
            conn.execute(
                """
                INSERT INTO account_state
                    (user_id, account_id, favourite_symbols_json, chart_layout,
                     notifications_enabled, extra_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(user_id, account_id) DO UPDATE SET
                    favourite_symbols_json=excluded.favourite_symbols_json,
                    chart_layout=excluded.chart_layout,
                    notifications_enabled=excluded.notifications_enabled,
                    extra_json=excluded.extra_json
                """,
                (
                    pref.user_id,
                    pref.account_id,
                    fav_json,
                    pref.chart_layout,
                    1 if pref.notifications_enabled else 0,
                    extra_json,
                ),
            )

    def __repr__(self) -> str:
        return f"LocalStateStore(path={self._path})"


# ── Helpers ───────────────────────────────────────────────────────────────────


def _ensure_tables(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(str(path)) as conn:
        conn.executescript(_SCHEMA)


def _default_jwt_secret(db_path: Path) -> str:
    import hashlib
    import os

    base = os.environ.get("CTRADER_JWT_SECRET", str(db_path.absolute()))
    return hashlib.sha256(base.encode()).hexdigest()
