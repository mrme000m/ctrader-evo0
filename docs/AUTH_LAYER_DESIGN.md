# Auth Layer — Design & Implementation

**Date:** 2026-07-08
**Status:** Implemented
**Research:** `docs/AUTH_LAYER_RESEARCH.md`

---

## 0. Two Deployment Modes, One Interface

The auth layer supports two operational modes through abstract base classes (ABCs).
`AuthenticatedHub` works identically in both modes — the difference is which
concrete backend classes are injected at construction time.

### Mode A: Self-Hosted (Python SDK + Local SQLite)

```
┌─────────────────────────────────────────────────────┐
│  aiohttp server (existing create_app())             │
│                                                     │
│  ┌───────────────────────────────────────────────┐  │
│  │  auth/middleware.py                           │  │
│  │  Auth: Bearer JWT token                       │  │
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
and the Python backend writes row updates. No Appwrite Functions are needed —
the Python SDK handles token refresh in-process.

---

## 1. Class Architecture

```
ctrader_openapi/auth/
├── __init__.py              # Public API: AuthenticatedHub, backends, exceptions
├── exceptions.py            # AuthError hierarchy
├── common.py                # ABCs (AuthBackend, LinkStore, ConfigStore, StateStore) + dataclasses
├── vault.py                 # LocalTokenVault (AES-GCM encrypted cTrader tokens)
├── hub.py                   # AuthenticatedHub (user-scoped CTraderHub wrapper)
├── middleware.py             # aiohttp auth middleware (Bearer JWT → request["user_id"])
├── registry.py               # Backend factory: auto-detect from env/config
│
└── backends/
    ├── __init__.py           # Re-exports all backends
    ├── local_backend.py      # Mode A: SQLite-based identity + link + config + state
    └── appwrite_backend.py   # Mode B: Appwrite Auth + TablesDB
```

### 1.1 Shared Types (`common.py`)

```python
@dataclass(slots=True)
class UserIdentity:
    user_id: str
    email: str = ""
    name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

@dataclass(slots=True)
class LinkedAccount:
    user_id: str
    account_id: int
    is_live: bool = False
    broker_name: str = ""
    account_number: int = 0
    label: str = ""
    linked_at: float = 0.0

@dataclass(slots=True)
class UserConfig:
    user_id: str
    default_environment: str = "demo"       # "demo" or "live"
    preferred_currency: str = "USD"
    settings: dict[str, Any] = field(default_factory=dict)

@dataclass(slots=True)
class AccountPreference:
    user_id: str
    account_id: int
    favourite_symbols: list[int] = field(default_factory=list)
    chart_layout: str = ""
    notifications_enabled: bool = True
    extra: dict[str, Any] = field(default_factory=dict)
```

### 1.2 Abstract Base Classes (`common.py`)

```python
class AuthBackend(ABC):
    async def register(self, email: str, password: str, name: str = "") -> UserIdentity: ...
    async def login(self, email: str, password: str) -> tuple[UserIdentity, str]: ...
    async def validate_token(self, token: str) -> UserIdentity | None: ...
    async def logout(self, token: str) -> None: ...
    async def delete_user(self, user_id: str) -> None: ...

class LinkStore(ABC):
    async def link_account(self, account: LinkedAccount) -> None: ...
    async def unlink_account(self, user_id: str, account_id: int) -> bool: ...
    async def get_linked_accounts(self, user_id: str) -> list[LinkedAccount]: ...
    async def get_owner(self, account_id: int) -> str | None: ...

class ConfigStore(ABC):
    async def get_config(self, user_id: str) -> UserConfig: ...
    async def save_config(self, config: UserConfig) -> None: ...

class StateStore(ABC):
    async def get_preference(self, user_id: str, account_id: int) -> AccountPreference: ...
    async def save_preference(self, pref: AccountPreference) -> None: ...
```

All methods return typed dataclasses (not raw dicts). `AuthBackend.login()` returns
both the identity and a session token string. `validate_token()` returns `None` for
invalid/expired tokens.

### 1.3 Backend Registry (`registry.py`)

```python
def create_backends(
    mode: str | None = None,
    vault: LocalTokenVault | None = None,
    **overrides: Any,
) -> tuple[AuthBackend, LinkStore, ConfigStore, StateStore, LocalTokenVault]:
```

Reads `CTRADER_AUTH_MODE` env var (`"local"` or `"appwrite"`). In Appwrite mode,
reads `CTRADER_APPWRITE_ENDPOINT`, `CTRADER_APPWRITE_PROJECT_ID`,
`CTRADER_APPWRITE_API_KEY`, and `CTRADER_APPWRITE_DATABASE_ID` from environment.

---

## 2. Backend Implementations

### 2.1 Local Backend (`backends/local_backend.py`)

All four stores share one SQLite file (`auth.db`):

```sql
CREATE TABLE users (
    user_id       TEXT PRIMARY KEY,
    email         TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,          -- bcrypt
    name          TEXT NOT NULL DEFAULT '',
    created_at    REAL NOT NULL DEFAULT (unixepoch())
);

CREATE TABLE linked_accounts (
    user_id         TEXT NOT NULL,
    account_id      INTEGER NOT NULL,
    is_live         INTEGER NOT NULL DEFAULT 0,
    broker_name     TEXT NOT NULL DEFAULT '',
    account_number  INTEGER NOT NULL DEFAULT 0,
    label           TEXT NOT NULL DEFAULT '',
    linked_at       REAL NOT NULL DEFAULT (unixepoch()),
    PRIMARY KEY (user_id, account_id)
);

CREATE TABLE user_config (
    user_id              TEXT PRIMARY KEY,
    default_environment  TEXT NOT NULL DEFAULT 'demo',
    preferred_currency   TEXT NOT NULL DEFAULT 'USD',
    settings_json        TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE account_state (
    user_id                 TEXT NOT NULL,
    account_id              INTEGER NOT NULL,
    favourite_symbols_json  TEXT NOT NULL DEFAULT '[]',
    chart_layout            TEXT NOT NULL DEFAULT '',
    notifications_enabled   INTEGER NOT NULL DEFAULT 1,
    extra_json              TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (user_id, account_id)
);
```

**Classes:**

| Class | Implements | Description |
|-------|-----------|-------------|
| `LocalAuthBackend` | `AuthBackend` | bcrypt password hashing, HS256 JWT issuance (secret derived from db path), stateless logout |
| `LocalLinkStore` | `LinkStore` | Upsert-based linking with `ON CONFLICT DO UPDATE` |
| `LocalConfigStore` | `ConfigStore` | Single-row-per-user with JSON settings blob |
| `LocalStateStore` | `StateStore` | Per-account preferences with JSON fields for symbols and extras |

JWT expiry defaults to 15 minutes. Override via `CTRADER_JWT_SECRET` env var or
`jwt_secret=` constructor param.

### 2.2 Appwrite Backend (`backends/appwrite_backend.py`)

Uses the Appwrite Python SDK (`appwrite>=21.0.0`). Each backend class takes a
configured `appwrite.Client` and a `database_id`.

**TablesDB column schemas (must be created in Appwrite Console or via API):**

| Table | Columns |
|-------|---------|
| `linked_accounts` | `user_id` (string), `account_id` (integer), `is_live` (boolean), `broker_name` (string), `account_number` (integer), `label` (string), `linked_at` (float) |
| `user_config` | `user_id` (string, unique), `default_environment` (string), `preferred_currency` (string), `settings` (longtext — JSON) |
| `account_state` | `user_id` (string), `account_id` (integer), `favourite_symbols` (longtext — JSON), `chart_layout` (string), `notifications_enabled` (boolean), `extra` (longtext — JSON) |

**Classes:**

| Class | Implements | Description |
|-------|-----------|-------------|
| `AppwriteAuthBackend` | `AuthBackend` | `register()` via `account.create()`, `login()` via `create_email_password_session()` + `users.create_jwt()` (JWT returned as token), `validate_token()` via fresh `Client().set_jwt(jwt)` + `account.get()` |
| `AppwriteLinkStore` | `LinkStore` | Document ID = `{user_id}_{account_id}`, queries via `Query.equal("user_id", ...)` and `Query.equal("account_id", ...)`. Row column data accessed via `.data` attribute (v21 Row model). |
| `AppwriteConfigStore` | `ConfigStore` | Document ID = `user_id`, create+fallback-to-update for upsert. Row column data merged from `.data` via `_to_dict()`. |
| `AppwriteStateStore` | `StateStore` | Document ID = `{user_id}_{account_id}`, create+fallback-to-update for upsert. Row column data merged from `.data` via `_to_dict()`. |

**Row-level security:** Each document is created with `Permission.read/update/delete(Role.user(user_id))`.
`create` permission is handled at the table level in Appwrite Console.

**JWT validation:** Login creates a session then calls `users.create_jwt(user_id)` to generate a
server-side JWT token. The JWT is returned as the bearer token. Validation creates a fresh
`Client`, calls `set_jwt(token)`, then `account.get()`. If it succeeds, the token is valid.
No local JWT verification. Logout calls `users.delete_sessions(user_id)` after resolving
the user from the JWT.

---

## 3. AuthenticatedHub (`hub.py`)

The main API. Wraps `CTraderHub` with user identity, account ownership, and token management.

```python
class AuthenticatedHub:
    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        auth_backend: AuthBackend | None = None,
        link_store: LinkStore | None = None,
        config_store: ConfigStore | None = None,
        state_store: StateStore | None = None,
        vault: LocalTokenVault | None = None,
        transport_type: str = "tcp",
        token_url: str = "https://openapi.ctrader.com/apps/token",
        refresh_interval_seconds: int = 900,
    ):
```

When `auth_backend` is `None`, `create_backends()` is called automatically (reads env).
When provided directly, all four stores must be passed.

### Key public methods

**Authentication:**
- `register(email, password, name) → UserIdentity`
- `login(email, password) → (UserIdentity, str)` — returns identity + session token
- `validate_token(token) → UserIdentity | None`
- `logout(token) → None`

**Account linking:**
- `link_account(user_id, account_id, *, is_live, broker_name, account_number, label) → LinkedAccount`
- `unlink_account(user_id, account_id) → bool`
- `get_linked_accounts(user_id) → list[LinkedAccount]`
- `get_account_owner(account_id) → str | None`

**Trading session (load tokens from vault → register with hub):**
- `use_account(user_id, account_id) → bool` — loads one account's tokens
- `use_all_accounts(user_id) → dict[int, bool]` — loads all linked accounts

**Token vault (passthrough to `LocalTokenVault`):**
- `store_token(user_id, account_id, access_token, refresh_token, expires_at, meta)`
- `load_token(user_id, account_id) → dict | None`
- `delete_token(user_id, account_id) → bool`
- `list_tokens(user_id) → list[dict]`

**User config & preferences:**
- `get_user_config(user_id) → UserConfig` / `save_user_config(config)`
- `get_account_preference(user_id, account_id) → AccountPreference` / `save_account_preference(pref)`

**Background refresh:**
- `start_background_refresh()` — starts a 15-min asyncio loop checking all vault tokens
- `stop_background_refresh()` — cancels the loop

**Hub passthrough:** All `CTraderHub` methods (connect_all, send_order, subscribe_spots, etc.)
are accessible directly on `AuthenticatedHub` via `__getattr__`.

### Usage examples

```python
# Local mode (auto-detect from env)
hub = AuthenticatedHub(client_id="...", client_secret="...")
identity, token = await hub.login("user@example.com", "password")
await hub.link_account(identity.user_id, 45020829, is_live=False, broker_name="IC Markets")
await hub.use_all_accounts(identity.user_id)
await hub.connect_all()

# Appwrite mode (export CTRADER_AUTH_MODE=appwrite + env vars)
hub = AuthenticatedHub(client_id="...", client_secret="...")
identity, token = await hub.login("user@example.com", "password")
await hub.link_account(identity.user_id, 45020829)
await hub.use_all_accounts(identity.user_id)
await hub.connect_all()
```

---

## 4. Middleware (`middleware.py`)

Plugs into the existing `create_app()` aiohttp stack:

```python
def auth_middleware(hub: AuthenticatedHub) -> Callable:
```

**Behavior:**
- Exempt paths (`/`, `/health`, `/metrics`, `/api/connect`, `/api/auth/register`,
  `/api/auth/login`, `/callback`) + prefix exemptions (`/static/`, `/favicon.ico`,
  `/account/`) pass through without auth
- All other paths require `Authorization: Bearer <token>` header
- Calls `hub.validate_token(token)` — returns 401 on failure
- Sets `request["user_id"]`, `request["user_email"]`, `request["user_name"]` on success
- Catches unhandled exceptions and returns 500

**Usage in `create_app()`:**

```python
from ctrader_openapi.auth.middleware import auth_middleware

app = web.Application(middlewares=[auth_middleware(hub)])
```

---

## 5. LocalTokenVault (`vault.py`)

Encrypted local SQLite storage for cTrader OAuth tokens. Shared by both modes.

**File:** `~/.ctrader/vault.db` (configurable via `CTRADER_VAULT_PATH`)

```sql
CREATE TABLE tokens (
    user_id       TEXT NOT NULL,
    account_id    INTEGER NOT NULL,
    access_token  TEXT NOT NULL,   -- AES-GCM-256 encrypted (hex string)
    refresh_token TEXT NOT NULL,   -- AES-GCM-256 encrypted (hex string)
    expires_at    REAL NOT NULL,
    data          TEXT NOT NULL DEFAULT '{}',  -- JSON metadata blob
    PRIMARY KEY (user_id, account_id)
);
```

**Encryption:** AES-GCM-256 with per-user key derived via PBKDF2:
`key = PBKDF2(user_id, machine_secret, iterations=600000, salt="ctrader_vault_v1:{user_id}")`

The `machine_secret` defaults to a SHA-256 hash of hostname + home directory.
Override via `CTRADER_VAULT_SECRET` env var. If lost, tokens become unrecoverable —
users must re-link via OAuth.

**Methods:**
- `store_token(user_id, account_id, access_token, refresh_token, expires_at, meta)` — encrypts and upserts
- `load_token(user_id, account_id) → dict | None` — decrypts and returns
- `list_tokens(user_id) → list[dict]` — metadata only, no decryption
- `list_all_tokens() → list[dict]` — all tokens across all users, metadata only
- `delete_token(user_id, account_id) → bool`
- `count_tokens(user_id) → int`

**Token refresh:** The background loop in `AuthenticatedHub` calls `list_all_tokens()`,
checks `expires_at`, and calls the cTrader OAuth token endpoint for each expiring token.
Refreshed tokens are written back to the vault.

---

## 6. Integration Points with Existing Codebase

| Existing module | Change needed |
|-----------------|---------------|
| `ctrader_openapi/client/auth.py` | No change. TokenManager used as-is by vault for refresh. |
| `ctrader_openapi/server/rest.py` | Handlers check `request["user_id"]` after middleware sets it. |
| `ctrader_openapi/server/app.py` | Insert `auth_middleware(hub)` into middleware chain. |
| `ctrader_openapi/server/gateway.py` | WebSocket handler validates JWT from query param on connect. |
| `ctrader_openapi/__init__.py` | Add `AuthenticatedHub` to public API. No changes to `CTraderHub`. |
| `pyproject.toml` | `[auth]` deps: `bcrypt>=4.0, PyJWT>=2.0, cryptography>=41.0`. `[appwrite]`: `ctrader-openapi[auth] + appwrite>=21.0.0`. |
| `tests/` | `tests/test_auth.py` — 46 unit tests covering local backends, vault, registry, middleware helpers, and exceptions. |

---

## 7. Exception Hierarchy (`exceptions.py`)

```
AuthError (base)
├── AuthenticationFailed   — bad password, invalid JWT, expired session
├── TokenVaultError        — encryption/decryption/IO failure
├── AccountLinkError       — link/unlink/ownership conflict
├── BackendUnavailable     — Appwrite server down, SQLite locked
├── NotAuthenticated       — action requires auth but no valid session
└── ConfigError            — invalid/missing backend configuration
```

All exceptions inherit from `AuthError` so callers can catch a single base type
regardless of which backend is active.
