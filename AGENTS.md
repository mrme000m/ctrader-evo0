# AGENTS.md — ctrader-openapi

## Quick commands

```bash
# Install in editable mode with all dev + server deps
pip install -e ".[dev,server]"

# With auth layer (local mode — bcrypt + PyJWT + SQLite)
pip install -e ".[dev,server,auth]"

# Unit tests only (no live server connection needed)
pytest -m "not integration"

# Auth unit tests only (no external services)
pytest tests/test_auth.py -v

# Appwrite integration tests (requires .env with credentials)
pytest tests/test_appwrite_integration.py -v

# Full test run (needs valid tokens.json — see below)
pytest

# Lint + typecheck (run before committing)
ruff check . && mypy ctrader_openapi
```

## Python version

Requires `>=3.10`. The package name with underscores is `ctrader_openapi`; the pip install name is `ctrader-openapi`.

## Test system

~252 tests total (46 auth unit + 23 Appwrite integration + 183 core). Integration tests are tagged `@pytest.mark.integration` and connect to **live cTrader demo servers** over TCP. They require a valid `tokens.json` file at the repo root with account credentials. The conftest auto-refreshes expired tokens before tests run (hits `openapi.ctrader.com/apps/token`).

Appwrite integration tests (`tests/test_appwrite_integration.py`) require `.env` with `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`, `APPWRITE_API_KEY` (or `CTRADER_APPWRITE_*` equivalents). They create a test database, tables, a test user, run all backend operations, and clean up on completion.

To get fresh tokens for testing: `ctrader-server` → open http://localhost:3300 → Connect → complete OAuth → `tokens.json` is populated.

Tests use `pytest-asyncio` with `asyncio_mode = "auto"` and session-scoped event loops.

## Architecture

```
ctrader_openapi/
├── auth/           # User identity, account linking, encrypted token vault
│   └── backends/   # local_backend.py (SQLite+bcrypt), appwrite_backend.py (TablesDB)
├── client/         # Transport, protocol, market data, execution, auth, state, strategies, indicators
├── server/         # aiohttp server: dashboard, REST API, WebSocket gateway
├── common/         # Config, models, enums, constants
├── convenience/    # TradingAccount high-level wrapper (human-readable order methods)
└── storage/        # Tick/bar SQLite persistence
```

`CTraderHub` (`ctrader_openapi/__init__.py`) is the recommended entry point for applications. `AuthenticatedHub` (`ctrader_openapi/auth/hub.py`) wraps `CTraderHub` with user authentication and account ownership.

## Lint / typecheck quirks

- Ruff: line-length 100, `select = ["E", "F", "I", "W", "UP", "B", "C4", "SIM"]`, ignores `E501`
- MyPy is strict: `disallow_untyped_defs = true`, `warn_return_any = true`
- Appwrite SDK has no type stubs — `[import-untyped]` errors are expected and match the pre-existing pattern for protobuf modules.

## Integration test prerequisites

Integration tests need:
- `CTRADER_CLIENT_ID` and `CTRADER_CLIENT_SECRET` in `.env` (copy from `.env.example`)
- `tokens.json` with a valid demo account token (obtained via OAuth flow through `ctrader-server`)
- Tests will auto-skip if tokens are invalid/expired and can't be refreshed

Appwrite integration tests additionally need:
- `APPWRITE_ENDPOINT`, `APPWRITE_PROJECT_ID`, `APPWRITE_API_KEY` in `.env`
- `CTRADER_APPWRITE_DATABASE_ID` (optional, defaults to `ctrader_auth_test`)
- Tests auto-cleanup any leftover test database and users from prior runs

## Known issues (see docs/GAPS.md)

- `RiskManager` (`client/risk.py`) exists but is not wired into the execution path — the deprecation warning in old code pointed to a non-existent `framework.risk.RiskGate`. Risk checks are the caller's responsibility.
- Token refresh through `TokenManager.refresh()` persists to disk but does **not** propagate to in-memory account records in `MultiAccountConnection._accounts`.
- No CI/CD pipeline configured. No Dockerfile.
- Server metrics route exists (`/metrics`) but is not wired to the `ClientMetrics` subsystem.

## Auth layer (implemented — `ctrader_openapi/auth/`)

Full design rationale in `docs/AUTH_LAYER_DESIGN.md`. Appwrite research constraints in `docs/AUTH_LAYER_RESEARCH.md`.

### Install

```bash
# Local mode (SQLite + bcrypt + PyJWT)
pip install ctrader-openapi[auth]

# Appwrite mode (adds Appwrite SDK)
pip install ctrader-openapi[appwrite]
```

### Two modes, one interface (ABC-based)

The auth layer uses abstract base classes in `common.py` with two concrete backends:

| Mode | Auth | Links | Config | State | UI |
|------|------|-------|--------|-------|----|
| **Local** — self-hosted | bcrypt in SQLite | `linked_accounts` SQLite table | SQLite row w/ JSON | SQLite row w/ JSON | aiohttp webui/ templates |
| **Appwrite** — cloud-hosted | Appwrite Auth (JWT) | TablesDB `linked_accounts` table | TablesDB `user_config` row | TablesDB `account_state` row | Appwrite Sites (JS Realtime) |

`AuthenticatedHub` works identically in both modes. Only the injected backend instances differ.

### Key classes

| Class | File | Purpose |
|-------|------|---------|
| `AuthenticatedHub` | `auth/hub.py` | User-scoped cTrader hub. Wraps `CTraderHub` with login, link, vault, background refresh |
| `LocalTokenVault` | `auth/vault.py` | AES-GCM-256 encrypted SQLite at `~/.ctrader/vault.db`. Per-user key via PBKDF2 |
| `auth_middleware` | `auth/middleware.py` | aiohttp middleware — Bearer JWT → `request["user_id"]` |
| `create_backends` | `auth/registry.py` | Factory. Reads `CTRADER_AUTH_MODE` env var |

### Token vault (shared)

cTrader tokens are **never** stored in Appwrite. They live in a local AES-GCM-256 encrypted SQLite vault (`~/.ctrader/vault.db`). Per-user encryption key = `PBKDF2(user_id + machine_secret)`. Token refresh runs as an in-process background asyncio task — no serverless function needed.

### Appwrite constraints

- Appwrite Python SDK v21.0.0 (`pip install appwrite`), service is `TablesDB` not the old `Databases`
- Queries use `Query.equal()`, `Query.limit()` etc. from `appwrite.query` — NOT the old string-format `equal("field","val")`
- **No Python Realtime SDK** — the existing SDK WebSocket gateway handles realtime streaming, not Appwrite Realtime
- JWT validation: login creates a JWT via `users.create_jwt()`, validation uses `client.set_jwt(token)` + `account.get()`
- Row model column data lives in `.data` attribute (not in `model_dump()`). `_to_dict()` helper merges `.data` for transparent access
- Client has no public getters (`get_endpoint`, `get_project` removed) — store endpoint/project at init
- TablesDB has no JSON column type — use separate rows/`longtext` for structured data
- Auth deps are split: `[auth]` = `bcrypt>=4.0, PyJWT>=2.0, cryptography>=41.0` (local), `[appwrite]` = `ctrader-openapi[auth] + appwrite>=21.0.0`
