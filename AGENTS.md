# AGENTS.md — ctrader-openapi

## Quick commands

```bash
# Install in editable mode with all dev + server deps
pip install -e ".[dev,server]"

# Unit tests only (no live server connection needed)
pytest -m "not integration"

# Full test run (needs valid tokens.json — see below)
pytest

# Lint + typecheck (run before committing)
ruff check . && mypy ctrader_openapi
```

## Python version

Requires `>=3.10`. The package name with underscores is `ctrader_openapi`; the pip install name is `ctrader-openapi`.

## Test system

183 tests total. Integration tests are tagged `@pytest.mark.integration` and connect to **live cTrader demo servers** over TCP. They require a valid `tokens.json` file at the repo root with account credentials. The conftest auto-refreshes expired tokens before tests run (hits `openapi.ctrader.com/apps/token`).

To get fresh tokens for testing: `ctrader-server` → open http://localhost:3300 → Connect → complete OAuth → `tokens.json` is populated.

Tests use `pytest-asyncio` with `asyncio_mode = "auto"` and session-scoped event loops.

## Architecture

```
ctrader_openapi/
├── client/         # Transport, protocol, market data, execution, auth, state, strategies, indicators
├── server/         # aiohttp server: dashboard, REST API, WebSocket gateway
├── common/         # Config, models, enums, constants
├── convenience/    # TradingAccount high-level wrapper (human-readable order methods)
└── storage/        # Tick/bar SQLite persistence
```

`CTraderHub` (`ctrader_openapi/__init__.py`) is the recommended entry point for applications. It wraps `MultiAccountSessionManager` which manages one shared TCP connection per environment (demo/live) for all accounts.

## Lint / typecheck quirks

- Ruff: line-length 100, `select = ["E", "F", "I", "W", "UP", "B", "C4", "SIM"]`, ignores `E501`
- MyPy is strict: `disallow_untyped_defs = true`, `warn_return_any = true`

## Integration test prerequisites

Integration tests need:
- `CTRADER_CLIENT_ID` and `CTRADER_CLIENT_SECRET` in `.env` (copy from `.env.example`)
- `tokens.json` with a valid demo account token (obtained via OAuth flow through `ctrader-server`)
- Tests will auto-skip if tokens are invalid/expired and can't be refreshed

## Known issues (see docs/GAPS.md)

- `RiskManager` (`client/risk.py`) exists but is not wired into the execution path — the deprecation warning in old code pointed to a non-existent `framework.risk.RiskGate`. Risk checks are the caller's responsibility.
- Token refresh through `TokenManager.refresh()` persists to disk but does **not** propagate to in-memory account records in `MultiAccountConnection._accounts`.
- No CI/CD pipeline configured. No Dockerfile.
- Server metrics route exists (`/metrics`) but is not wired to the `ClientMetrics` subsystem.

## Auth layer (in design — see docs/)

An Appwrite-based auth addon is designed in `docs/AUTH_LAYER_DESIGN.md`. Key research constraints documented in `docs/AUTH_LAYER_RESEARCH.md`:

- Appwrite Python SDK v16.0.0 (`pip install appwrite`), service is `TablesDB` not the old `Databases`
- **No Python Realtime SDK** — the existing SDK WebSocket gateway handles realtime streaming, not Appwrite Realtime
- JWT validation is done by calling `account.get()` with `set_jwt()`, not local verification
- TablesDB has no JSON column type — use separate rows/`longtext` for structured data
- Auth deps go in `[project.optional-dependencies] auth = ["appwrite>=16.0.0"]`

### Two modes, one interface (ABC-based)

The auth layer uses abstract base classes (`common.py`) with two concrete backends:

| Mode | Auth | Links | Config | State | UI |
|------|------|-------|--------|-------|----|
| **Local** — self-hosted | bcrypt in SQLite | `linked_accounts` SQLite table | SQLite row w/ JSON | SQLite row w/ JSON | aiohttp webui/ templates |
| **Appwrite** — cloud-hosted | Appwrite Auth (JWT) | TablesDB `linked_accounts` table | TablesDB `user_config` row | TablesDB `account_state` row | Appwrite Sites (JS Realtime) |

`AuthenticatedHub` works identically in both modes. Only the injected backend instances differ.

### Token vault (shared)

cTrader tokens are **never** stored in Appwrite. They live in a local AES-GCM-256 encrypted SQLite vault (`~/.ctrader/vault.db`). Per-user encryption key = `PBKDF2(user_id + machine_secret)`. Token refresh runs as an in-process background asyncio task — no serverless function needed.
