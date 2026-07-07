# Auth Layer — Unified Design

**Date:** 2026-07-08
**Status:** Design Proposal
**Research:** `docs/AUTH_LAYER_RESEARCH.md`

---

## 0. Two Deployment Modes, One Interface

The auth layer supports two operational modes through a **backend abstraction layer**.
The same `AuthenticatedHub` class works identically in both modes — the difference is
which concrete backend classes are injected at construction time.

### Mode A: Self-Hosted (Python SDK + Local SQLite)

```
┌─────────────────────────────────────────────────────┐
│  aiohttp server (existing create_app())             │
│                                                     │
│  ┌───────────────────────────────────────────────┐  │
│  │  auth/middleware.py                           │  │
│  │  Auth: Bearer token / API key / session cookie │  │
│  └───────────────────────────────────────────────┘  │
│                                                     │
│  ┌───────────────────────────────────────────────┐  │
│  │  auth/backends/local_backend.py               │  │
│  │  Identity:     bcrypt hashes in SQLite         │  │
│  │  Link store:   SQLite linked_accounts table    │  │
│  │  Config store: SQLite user_config table        │  │
│  │  State store:  SQLite account_state table      │  │
│  └───────────────────────────────────────────────┘  │
│                                                     │
│  ┌───────────────────────────────────────────────┐  │
│  │  Existing webui/ (templates + static)          │  │
│  │  Served by aiohttp, login form, dashboard      │  │
│  └───────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────┘
```

### Mode B: Appwrite-Hosted (Appwrite Sites + TablesDB + Auth)

```
┌──────────────────┐   ┌──────────────────────────────┐
│  Appwrite Sites   │   │  aiohttp server (headless)   │
│  (UI hosted here) │   │                              │
│                   │   │  auth/middleware.py           │
│  Appwrite Auth    │   │  Auth: Appwrite JWT via       │
│  (user identity)  │──▶│  Bearer token header          │
│                   │   │                              │
│  Appwrite TablesDB│   │  auth/backends/               │
│  linked_accounts  │   │  appwrite_backend.py          │
│  user_config      │   │  Identity: account.get()      │
│  account_state    │   │  Link store: TablesDB rows    │
│                   │   │  Config store: TablesDB rows  │
│  Appwrite Realtime│   │  State store: TablesDB rows   │
│  (JS SDK in UI)   │   │                              │
└──────────────────┘   └──────────────────────────────┘
```

In Mode B, the UI subscribes to Appwrite Realtime via the JS SDK (not the Python SDK),
and the Python backend writes row updates. The Appwrite Functions are NOT used — the
Python SDK handles token refresh in-process.

---

## 1. Class Architecture

```
ctrader_openapi/auth/
├── __init__.py              # Public API: AuthenticatedHub, backends
├── hub.py                   # AuthenticatedHub (user-scoped CTraderHub wrapper)
├── middleware.py             # aiohttp auth middleware (Bearer/JWT → user_id)
├── vault.py                 # LocalTokenVault (AES-GCM encrypted cTrader tokens)
├── common.py                # ABCs + shared types
│
├── backends/
│   ├── __init__.py           # Re-exports all backends
│   ├── local_backend.py      # Mode A: SQLite-based identity + link + config
│   ├── appwrite_backend.py   # Mode B: Appwrite Auth + TablesDB
│   └── registry.py           # Backend factory: auto-detect from env/config
│
├── cli.py                    # ctrader-auth CLI (login, link, trade, status)
└── mcp.py                    # MCP server factory
```

### 1.1 Abstract Base Classes (`common.py`)

These ABCs define the contract. Every backend implements them. Well-documented
with usage notes so someone switching between modes knows what to expect.

```python
# ── ctrader_openapi/auth/common.py ──

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

@dataclass
class LinkedAccount:
    """One cTrader broker account linked to a system user."""
    account_id: int
    is_live: bool = False
    label: str = ""          # User-chosen name like "My Demo"
    broker_name: str = ""    # e.g., "IC Markets"
    ctid: str = ""           # cTrader trader login email/name
    created_at: float = 0.0


# ── Auth Identity ─────────────────────────────────────────────────────────

class AuthBackend(ABC):
    """Validate user credentials and return a stable user_id.

    Each mode provides its own implementation:

    * LocalBackend — bcrypt-verified passwords against local SQLite.
    * AppwriteBackend — validates an Appwrite JWT via ``account.get()``.
    * StaticAPIKeys — compare against a pre-loaded dict (for bots).
    """

    @abstractmethod
    async def authenticate(self, credential: str) -> str | None:
        """Given a credential (JWT, API key, password), return user_id or None."""
        ...

    @abstractmethod
    async def create_user(self, email: str, password: str, **meta) -> str:
        """Register a new user. Returns user_id. Raises on conflict."""
        ...


# ── Account Linking ───────────────────────────────────────────────────────

class LinkStore(ABC):
    """Store which broker accounts belong to which system user.

    * LocalLinkStore — SQLite rows in ``auth.db``.
    * AppwriteLinkStore — TablesDB rows in the ``linked_accounts`` table.
    """

    @abstractmethod
    async def link(self, user_id: str, account_id: int, is_live: bool,
                   *, label: str = "", broker_name: str = "",
                   ctid: str = "") -> None:
        """Associate a broker account with a system user."""
        ...

    @abstractmethod
    async def unlink(self, user_id: str, account_id: int) -> None:
        """Remove the association."""
        ...

    @abstractmethod
    async def list(self, user_id: str) -> list[LinkedAccount]:
        """Return all linked accounts for a user."""
        ...


# ── User Config ───────────────────────────────────────────────────────────

class ConfigStore(ABC):
    """User preferences and default settings.

    * LocalConfigStore — SQLite row with JSON column.
    * AppwriteConfigStore — TablesDB ``user_config`` row.
    """

    @abstractmethod
    async def get(self, user_id: str) -> dict[str, Any]:
        """Return user config dict. Empty dict if no config yet."""
        ...

    @abstractmethod
    async def set(self, user_id: str, config: dict[str, Any]) -> None:
        """Replace user config (upsert)."""
        ...


# ── Account State ─────────────────────────────────────────────────────────

class StateStore(ABC):
    """Point-in-time snapshot of a trading account (balance, positions, orders).

    Written by the SDK on connect and after significant events. Read by dashboards.

    * LocalStateStore — SQLite row.
    * AppwriteStateStore — TablesDB ``account_state`` row.
    """

    @abstractmethod
    async def get(self, user_id: str, account_id: int) -> dict[str, Any] | None:
        """Return the last-written state snapshot, or None."""
        ...

    @abstractmethod
    async def set(self, user_id: str, account_id: int, state: dict[str, Any]) -> None:
        """Upsert the state snapshot."""
        ...
```

### 1.2 Backend Registry (`backends/registry.py`)

Auto-detects mode from environment or explicit config:

```python
# ── ctrader_openapi/auth/backends/registry.py ──

from ctrader_openapi.auth.common import AuthBackend, ConfigStore, LinkStore, StateStore
from ctrader_openapi.auth.backends.local_backend import (
    LocalAuthBackend, LocalConfigStore, LocalLinkStore, LocalStateStore,
)
from ctrader_openapi.auth.backends.appwrite_backend import (
    AppwriteAuthBackend, AppwriteConfigStore, AppwriteLinkStore, AppwriteStateStore,
)

def create_backends(
    mode: str | None = None,
    *,
    appwrite_endpoint: str | None = None,
    appwrite_project_id: str | None = None,
    appwrite_api_key: str | None = None,
) -> tuple[AuthBackend, LinkStore, ConfigStore, StateStore]:
    """Factory that returns the four backend instances for the given mode.

    ``mode`` is read from ``CTRADER_AUTH_MODE`` env var if not provided:
    * ``"local"`` — self-hosted SQLite.
    * ``"appwrite"`` — Appwrite Auth + TablesDB.
    * ``None`` / ``"auto"`` — detect from available config.

    All local backends share the same SQLite file: ``~/.ctrader/auth.db``.
    """
    ...
```

---

## 2. Backend Implementations

### 2.1 Local Backend (`backends/local_backend.py`)

Everything lives in a single SQLite file: `~/.ctrader/auth.db`.

```sql
-- Schema created on first access via _init_db()

CREATE TABLE IF NOT EXISTS users (
    user_id    TEXT PRIMARY KEY,          -- UUIDv4, generated on registration
    email      TEXT UNIQUE NOT NULL,
    password   TEXT NOT NULL,             -- bcrypt hash
    api_key    TEXT UNIQUE,               -- SHA-256 hash of API key
    created_at REAL NOT NULL              -- unix timestamp
);

CREATE TABLE IF NOT EXISTS linked_accounts (
    user_id      TEXT NOT NULL,           -- FK → users.user_id
    account_id   INTEGER NOT NULL,        -- cTrader account ID
    is_live      INTEGER DEFAULT 0,       -- 0=demo, 1=live
    label        TEXT DEFAULT '',
    broker_name  TEXT DEFAULT '',
    ctid         TEXT DEFAULT '',
    created_at   REAL NOT NULL,
    PRIMARY KEY (user_id, account_id)
);

CREATE TABLE IF NOT EXISTS user_config (
    user_id TEXT PRIMARY KEY,
    config  TEXT NOT NULL DEFAULT '{}',   -- JSON blob (opaque to SQL)
    FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE TABLE IF NOT EXISTS account_state (
    user_id     TEXT NOT NULL,
    account_id  INTEGER NOT NULL,
    state       TEXT NOT NULL DEFAULT '{}',  -- JSON blob
    updated_at  REAL NOT NULL,
    PRIMARY KEY (user_id, account_id)
);
```

**Key design notes for local mode:**

- `vault.db` (encrypted tokens) is a **separate file** from `auth.db` (user identity).
  This ensures cTrader tokens are never stored alongside identity data.
- `api_key` column stores SHA-256 hashes, not plaintext. API key generation produces
  a `ctrader_sk_live_XXXX` key — plaintext shown once to user, hash stored in DB.
- `password` column uses bcrypt (via `passlib` or stdlib `hashlib` wrap).
- `config` and `state` columns are JSON blobs. Not queried via SQL — loaded whole
  and deserialized. This is fine because each is user-scoped and small (<10 KB).
- All methods are synchronous internally (SQLite is thread-safe via WAL) but wrapped
  with `async def` to match the ABC contract — using `asyncio.to_thread()` for
  the actual DB calls.

**Implementation sketch:**

```python
# ── ctrader_openapi/auth/backends/local_backend.py ──

import sqlite3
import uuid
import hashlib
import hmac
import secrets
import json
import time
from pathlib import Path

from ctrader_openapi.auth.common import (
    AuthBackend, LinkStore, ConfigStore, StateStore, LinkedAccount
)

_DEFAULT_DB = Path.home() / ".ctrader" / "auth.db"

class LocalAuthBackend(AuthBackend):
    """Self-hosted auth using bcrypt-hashed passwords in local SQLite.

    Credential types accepted by ``authenticate()``:
    * Email + password (colon-separated): ``"user@example.com:secret123"``
    * API key: ``"ctrader_sk_live_XXXX..."``
    """

    def __init__(self, db_path: str | Path = _DEFAULT_DB):
        self._db = Path(db_path)
        self._db.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _init_db(self):
        with self._conn() as c:
            c.executescript("""
                CREATE TABLE IF NOT EXISTS users (...);
                CREATE TABLE IF NOT EXISTS linked_accounts (...);
                ...
            """)

    def _conn(self):
        return sqlite3.connect(str(self._db), check_same_thread=False)

    async def authenticate(self, credential: str) -> str | None:
        if ":" in credential:
            # email:password mode
            email, password = credential.split(":", 1)
            return await self._auth_email(email, password)
        if credential.startswith("ctrader_sk_"):
            return await self._auth_api_key(credential)
        return None

    async def create_user(self, email: str, password: str, **meta) -> str:
        user_id = uuid.uuid4().hex
        # Store bcrypt hash of password
        ...

# Similar: LocalLinkStore, LocalConfigStore, LocalStateStore
# Each wraps the same SQLite file but operates on different tables.
```

### 2.2 Appwrite Backend (`backends/appwrite_backend.py`)

Uses the Appwrite Python SDK (`appwrite>=16.0.0`) exclusively. No Appwrite Functions.

```python
# ── ctrader_openapi/auth/backends/appwrite_backend.py ──

from appwrite.client import Client
from appwrite.services.tables_db import TablesDB
from appwrite.services.account import Account
from appwrite.id import ID
from appwrite.permission import Permission
from appwrite.role import Role
from appwrite.query import Query

from ctrader_openapi.auth.common import (
    AuthBackend, LinkStore, ConfigStore, StateStore, LinkedAccount
)

# Database + table IDs — constants so they can be changed in one place.
DB_ID = "ctrader"
TABLE_LINKED_ACCOUNTS = "linked_accounts"
TABLE_USER_CONFIG = "user_config"
TABLE_ACCOUNT_STATE = "account_state"


class AppwriteAuthBackend(AuthBackend):
    """Appwrite Auth backend. Validates JWT via ``account.get()``.

    IMPORTANT: There is no local JWT signing verification in the Appwrite pattern.
    Validation is done by making an authenticated API call with ``set_jwt()``.
    If the call succeeds, the JWT is valid and we get the user_id from the response.

    Rate-limit note: Each ``authenticate()`` call makes one HTTP request to Appwrite.
    This is fine for login/auth flows but unsuitable for high-frequency API calls.
    For high-frequency calls, validate once and cache the user_id in a signed cookie
    or short-lived server-side session (not implemented here — caller's responsibility).
    """

    def __init__(self, endpoint: str, project_id: str, api_key: str):
        self._endpoint = endpoint
        self._project_id = project_id
        self._api_key = api_key
        self._admin = Client()
        self._admin.set_endpoint(endpoint)
        self._admin.set_project(project_id)
        self._admin.set_key(api_key)

    async def authenticate(self, credential: str) -> str | None:
        """Validate an Appwrite JWT. Returns user_id ($id) on success."""
        client = Client()
        client.set_endpoint(self._endpoint)
        client.set_project(self._project_id)
        client.set_jwt(credential)
        try:
            user = Account(client).get()  # This IS the validation call
            return user["$id"]
        except Exception:
            return None

    async def create_user(self, email: str, password: str, **meta) -> str:
        """Register a user via Appwrite Auth. Note: this requires the
        Appwrite Users service, which is a separate endpoint from Account.
        The API key must have users:write scope.
        """
        ...
```

**Appwrite TablesDB column types used (no JSON columns — critical constraint):**

```
Table: linked_accounts
  user_id        string   — Appwrite user $id
  account_id     integer  — cTrader account ID
  is_live        boolean  — true = live
  label          string   — user label
  broker_name    string   — broker display name
  ctid           string   — cTrader trader login
  created_at     datetime

Table: user_config
  user_id            string   — PK
  default_symbol     string   — e.g., "EURUSD"
  risk_per_trade_pct float    — e.g., 1.0
  default_leverage   integer  — e.g., 100
  preferences_json   longtext — opaque JSON for extensibility (serialized dict)

Table: account_state
  user_id       string   — PK (with account_id)
  account_id    integer  — PK
  balance       float
  equity        float
  margin_used   float
  free_margin   float
  positions_json  longtext  — serialized JSON array of open positions
  orders_json     longtext  — serialized JSON array of pending orders
  updated_at    datetime
```

**Why `longtext` for JSON fields?** TablesDB has no native `json` or `object` column type.
The three options are: flatten into scalar columns, use separate rows, or store serialized
JSON in a `longtext` column. For `positions` and `orders` — which are snapshots of variable-length
lists — `longtext` with serialized JSON is the pragmatic choice. These fields are NOT queried;
they are loaded as a blob and deserialized in Python.

For `linked_accounts`, a separate row per link is the correct pattern because we DO query
(by user_id) and existing Table-level create permissions apply naturally.

---

## 3. AuthenticatedHub (`hub.py`)

The main API. Wraps `CTraderHub` with user identity + scoping + token management.

```python
# ── ctrader_openapi/auth/hub.py ──

class AuthenticatedHub:
    """User-scoped cTrader trading hub.

    Wraps ``CTraderHub`` with:
    * Identity verification via ``AuthBackend``.
    * Automatic account resolution from ``LinkStore``.
    * Encrypted cTrader token storage via ``LocalTokenVault``.
    * Background token refresh (15-min interval).
    * State sync to ``StateStore`` on significant events.

    Both self-hosted and Appwrite-hosted modes work identically.
    Only the backend instances injected at construction differ.

    Usage (self-hosted mode)::

        from ctrader_openapi.auth.backends.local_backend import (
            LocalAuthBackend, LocalLinkStore, LocalConfigStore, LocalStateStore,
        )
        hub = AuthenticatedHub(
            auth=LocalAuthBackend(),
            links=LocalLinkStore(),
            config=LocalConfigStore(),
            state=LocalStateStore(),
        )
        await hub.authenticate("user@example.com:secret123")
        await hub.connect()

    Usage (appwrite mode)::

        from ctrader_openapi.auth.backends.appwrite_backend import (
            AppwriteAuthBackend, AppwriteLinkStore, AppwriteConfigStore, AppwriteStateStore,
        )
        hub = AuthenticatedHub(
            auth=AppwriteAuthBackend(endpoint="...", project_id="...", api_key="..."),
            links=AppwriteLinkStore(...),
            config=AppwriteConfigStore(...),
            state=AppwriteStateStore(...),
        )
        await hub.authenticate(jwt_string)
        await hub.connect()

    Usage (auto-detect)::

        from ctrader_openapi.auth.backends.registry import create_backends
        auth, links, config, state = create_backends()
        hub = AuthenticatedHub(auth=auth, links=links, config=config, state=state)
        await hub.authenticate_from_env()  # reads CTRADER_AUTH_TOKEN
    """

    def __init__(
        self,
        auth: AuthBackend,
        links: LinkStore,
        config: ConfigStore,
        state: StateStore,
        *,
        vault_path: str | Path | None = None,
        client_id: str = "",
        client_secret: str = "",
    ):
        # Read cTrader client creds from env if not provided
        self._client_id = client_id or os.getenv("CTRADER_CLIENT_ID", "")
        self._client_secret = client_secret or os.getenv("CTRADER_CLIENT_SECRET", "")

        self._auth = auth
        self._links = links
        self._config = config
        self._state = state
        self._vault = LocalTokenVault(vault_path)

        self._hub: CTraderHub | None = None
        self._user_id: str | None = None
        self._refresh_task: asyncio.Task | None = None
        self._event_bus = AsyncEventBus()

    # ── Identity ───────────────────────────────────────────────────────────

    async def authenticate(self, credential: str) -> str:
        """Verify the credential and set the active user_id.

        credential:
            * Local mode: ``"email:password"`` or ``"ctrader_sk_XXXX..."``
            * Appwrite mode: Appwrite JWT string

        Returns user_id on success, raises ``AuthenticationError`` on failure.
        """
        user_id = await self._auth.authenticate(credential)
        if not user_id:
            raise AuthenticationError("Invalid credentials")
        self._user_id = user_id
        return user_id

    @classmethod
    def from_env(cls) -> "AuthenticatedHub":
        """Auto-configure from environment variables.

        Reads:
        * ``CTRADER_AUTH_MODE`` — "local" or "appwrite" or "auto"
        * ``CTRADER_AUTH_TOKEN`` — JWT or API key
        * ``CTRADER_CLIENT_ID``, ``CTRADER_CLIENT_SECRET`` — cTrader app creds
        * Appwrite mode also reads:
          ``APPWRITE_ENDPOINT``, ``APPWRITE_PROJECT_ID``, ``APPWRITE_API_KEY``
        """
        ...

    # ── Connection ─────────────────────────────────────────────────────────

    async def connect(self) -> None:
        """Connect all linked accounts for the authenticated user."""
        if not self._user_id:
            raise RuntimeError("Call authenticate() before connect()")

        linked_accounts = await self._links.list(self._user_id)
        tokens = await self._vault.load(self._user_id)
        if not tokens:
            raise NoTokensError(
                "No cTrader tokens found. Link an account first: ctrader-auth link"
            )

        self._hub = CTraderHub(
            client_id=self._client_id,
            client_secret=self._client_secret,
        )

        for acct in linked_accounts:
            await self._hub.add_account(
                account_id=acct.account_id,
                access_token=tokens.access_token,
                is_live=acct.is_live,
            )

        await self._hub.connect_all()
        self._start_background_refresh()
        self._wire_state_sync()

    async def disconnect(self) -> None:
        """Disconnect all connections and stop background tasks."""
        if self._refresh_task:
            self._refresh_task.cancel()
        if self._hub:
            await self._hub.disconnect_all()
        self._hub = None

    # ── Token management ───────────────────────────────────────────────────

    async def link_account(self, account_id: int, is_live: bool,
                           access_token: str, refresh_token: str,
                           expires_at: float, **meta) -> None:
        """Link a broker account and store its tokens.

        Called after the OAuth flow completes. Encrypts tokens in the vault
        and writes the link to the link store.
        """
        assert self._user_id
        await self._vault.store(self._user_id, access_token, refresh_token, expires_at)
        await self._links.link(self._user_id, account_id, is_live, **meta)

    async def unlink_account(self, account_id: int) -> None:
        """Remove a linked account and its tokens."""
        assert self._user_id
        # If this was the last account, clear the vault too
        await self._links.unlink(self._user_id, account_id)
        remaining = await self._links.list(self._user_id)
        if not remaining:
            await self._vault.delete(self._user_id)

    # ── Background refresh ─────────────────────────────────────────────────

    def _start_background_refresh(self) -> None:
        """Start a background task that checks token expiry every 15 minutes."""
        self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def _refresh_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(900)  # 15 minutes
                tokens = await self._vault.load(self._user_id)
                if not tokens or tokens.expires_in > 300:
                    continue
                # Refresh via cTrader token endpoint (same as existing client/auth.py)
                from ctrader_openapi.client.auth import TokenManager
                tm = TokenManager(self._client_id, self._client_secret, tokens)
                new_tokens = await tm.refresh()
                await self._vault.store(
                    self._user_id,
                    new_tokens.access_token,
                    new_tokens.refresh_token,
                    new_tokens.expires_at,
                )
            except asyncio.CancelledError:
                return
            except Exception:
                logger.exception("Background token refresh failed")

    # ── State sync ─────────────────────────────────────────────────────────

    def _wire_state_sync(self) -> None:
        """Hook into the event bus to write state snapshots on significant events."""
        self._hub.on_event(self._on_trading_event)

    async def _on_trading_event(self, event: StreamEvent) -> None:
        """After execution events and trader updates, write a fresh snapshot."""
        if event.event_type in ("EXECUTION_EVENT", "TRADER_UPDATE"):
            state = self._hub.account_state(event.payload.account_id)
            if state:
                await self._state.set(
                    self._user_id,
                    event.payload.account_id,
                    state.to_dict(),
                )

    # ── Proxied convenience methods ────────────────────────────────────────

    def account(self, symbol: str, is_live: bool = False) -> TradingAccount:
        """Return a TradingAccount for the first linked account matching the symbol."""
        ...

    @property
    def connected(self) -> bool:
        return self._hub is not None and self._hub.connected
```

---

## 4. Middleware (`middleware.py`)

Plugs into the existing `create_app()` with zero changes to the core server:

```python
# ── ctrader_openapi/auth/middleware.py ──

from aiohttp import web
from aiohttp.web_middleware import _Handler

from ctrader_openapi.auth.common import AuthBackend

def auth_middleware(auth_backend: AuthBackend) -> _Handler:
    """aiohttp middleware that extracts and validates user credentials.

    Extracts the credential from (in order of precedence):
    1. ``Authorization: Bearer <credential>`` header
    2. ``X-API-Key: <credential>`` header
    3. Session cookie ``ctrader_session`` (for browser-based flows)

    Sets ``request["user_id"]`` on success.
    Returns 401 if no valid credential is found.

    Usage::

        from ctrader_openapi.auth.middleware import auth_middleware
        from ctrader_openapi.auth.backends.local_backend import LocalAuthBackend

        app = create_app(...)
        app.middlewares.insert(0, auth_middleware(LocalAuthBackend()))

    Note: This middleware does NOT protect all routes automatically.
    Route handlers must check ``request.get("user_id")`` and scope their
    operations accordingly. Protected routes can use a simple decorator::

        from ctrader_openapi.auth.middleware import require_auth

        @require_auth
        async def api_trade(request):
            user_id = request["user_id"]
            ...
    """

    @web.middleware
    async def middleware(request: web.Request, handler) -> web.Response:
        # Skip auth for public endpoints (health, callback, static)
        if request.path in ("/health", "/callback", "/metrics") or \
           request.path.startswith("/static/"):
            return await handler(request)

        credential = _extract_credential(request)
        if not credential:
            return web.json_response({"error": "Missing authentication"}, status=401)

        user_id = await auth_backend.authenticate(credential)
        if not user_id:
            return web.json_response({"error": "Invalid credentials"}, status=401)

        request["user_id"] = user_id
        return await handler(request)

    return middleware
```

---

## 5. LocalTokenVault (`vault.py`)

Extracted as a standalone module because it's shared by both modes:

```python
# ── ctrader_openapi/auth/vault.py ──

class LocalTokenVault:
    """Encrypted local storage for cTrader access/refresh tokens.

    NEVER stores tokens in Appwrite or any remote service.
    Uses AES-GCM-256 with a per-user key derived from (user_id + machine_secret).

    File: ``~/.ctrader/vault.db``

    Table schema::

        CREATE TABLE tokens (
            user_id       TEXT PRIMARY KEY,
            access_token  BLOB NOT NULL,   -- AES-GCM-256 encrypted
            refresh_token BLOB NOT NULL,   -- AES-GCM-256 encrypted
            expires_at    REAL NOT NULL
        )

    The machine_secret is generated once by ``ctrader-auth setup`` and stored
    in ``~/.ctrader/machine.key``. If the machine key is lost, all tokens
    become unrecoverable — users must re-link their accounts via OAuth.
    """

    def __init__(self, path: str | Path | None = None):
        self._db_path = Path(path or (Path.home() / ".ctrader" / "vault.db"))
        self._machine_secret = self._load_machine_secret()
        self._init_db()

    async def store(self, user_id: str, access_token: str,
                    refresh_token: str, expires_at: float) -> None:
        key = self._derive_key(user_id)
        encrypted_access = aes_gcm_encrypt(access_token.encode(), key)
        encrypted_refresh = aes_gcm_encrypt(refresh_token.encode(), key)
        ...

    async def load(self, user_id: str) -> TokenPair | None:
        ...

    async def delete(self, user_id: str) -> None:
        ...
```

---

## 6. CLI Surface

```bash
# ── First-time setup ──
$ ctrader-auth setup
  Creates ~/.ctrader/{machine.key, auth.db, config.json}
  Prompts for CTRADER_CLIENT_ID, CTRADER_CLIENT_SECRET
  In Appwrite mode: prompts for APPWRITE_ENDPOINT, APPWRITE_PROJECT_ID, APPWRITE_API_KEY

# ── Self-hosted mode login ──
$ ctrader-auth login
  Email: user@example.com
  Password: ********
  ✓ Logged in as user_abc123. Token saved to ~/.ctrader/credentials.

# ── Appwrite mode login (opens browser for OAuth) ──
$ ctrader-auth login --mode appwrite
  Opening browser for Appwrite authentication...
  ✓ Logged in as user_abc123. JWT saved to ~/.ctrader/credentials.

# ── Link a cTrader account ──
$ ctrader-auth link
  Opens browser → cTrader OAuth consent → tokens captured → encrypted → linked
  ✓ Account 46659639 (IC Markets Demo) linked.

# ── List linked accounts ──
$ ctrader-auth linked
  Demo #46659639  IC Markets    "EURUSD tracking"   Connected
  Live #12345678  IC Markets    "Main account"       Disconnected

# ── Trading ──
$ ctrader-auth trade buy 0.1 EURUSD sl=1.0500 tp=1.0600
  ✓ Order submitted: market BUY 0.1 EURUSD @ 1.0542

# ── Status ──
$ ctrader-auth status
  User: user_abc123
  Demo account #46659639: Equity $10,042.50 | 1 position (EURUSD BUY 0.1 @ 1.0542)

# ── Generate API key (self-hosted mode only) ──
$ ctrader-auth create-api-key --label "trading-bot-1"
  ✓ New API key: ctrader_sk_live_aBcDeFgHiJkLmNoPqRsTuVwXyZ
    Store this securely — it won't be shown again.
```

---

## 7. Integration Points with Existing Codebase

| Existing module | Change needed |
|-----------------|---------------|
| `ctrader_openapi/client/auth.py` | No change. TokenManager used as-is by LocalTokenVault for refresh. |
| `ctrader_openapi/server/rest.py` | Handlers check `request["user_id"]` after middleware sets it. Minimal changes — mostly scoping queries to the user's accounts. |
| `ctrader_openapi/server/app.py` | `create_app()` accepts optional `auth_middleware` parameter. When provided, inserts it. When absent, existing behavior unchanged. |
| `ctrader_openapi/server/gateway.py` | WebSocket handler validates JWT from query param on connect, scopes events to user's accounts. |
| `ctrader_openapi/__init__.py` | Add `AuthenticatedHub` to public API. No changes to `CTraderHub`. |
| `pyproject.toml` | Add `[project.optional-dependencies] auth = ["appwrite>=16.0.0", "passlib>=1.7"]` |
| `tests/` | New `tests/test_auth.py` with unit tests for backends (mock Appwrite HTTP). |
