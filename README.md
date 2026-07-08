# ctrader-openapi

All-in-one cTrader Open API client, auth layer, and real-time WebSocket gateway for multi-account trading applications.

Install from GitHub and get a production-ready auth + trading + real-time data layer with **only 3 parameters**: your cTrader App ID, Secret, and Redirect URI.

---

## Quick Start

### 1. Install

```bash
pip install git+https://github.com/mrme000m/ctrader-evo0.git
# Or with all optional features (auth, indicators, analytics):
pip install "git+https://github.com/mrme000m/ctrader-evo0.git#egg=ctrader-openapi[all]"
```

The package is structured as a small core plus incremental, well-defined extras:

| Extra | Purpose | Key imports |
|-------|---------|-------------|
| *(base)* | Core connection, protocol, events, config, models | `CTraderHub`, `CTraderSession`, `CTRaderConfig` |
| `[trading]` | Order execution, position management, convenience wrapper | `ExecutionManager`, `TradingAccount` |
| `[market-data]` | Live subscriptions, tick/bar storage, query/analytics | `MarketDataStore`, `MarketDataStream`, `IndicatorService` |
| `[indicators]` | Technical indicators on OHLCV series (needs `numpy`) | `SMA`, `EMA`, `RSI`, `ATR` |
| `[auth]` | User identity, encrypted token vault, account linking | `AuthenticatedHub`, `LocalTokenVault` |
| `[server]` | aiohttp dashboard + REST + WebSocket gateway | `create_app` |
| `[all]` | Everything above | — |

By default `CTraderHub` keeps backwards-compatible behaviour (all layers enabled). Opt into a minimal core with `features={"trading": False, "market_data": False}`.

### 2. Configure

Set three environment variables (or pass them directly in code):

```bash
export CTRADER_CLIENT_ID="your-app-id"
export CTRADER_CLIENT_SECRET="your-app-secret"
export CTRADER_REDIRECT_URI="http://localhost:3300/callback"
```

> The `CTRADER_REDIRECT_URI` must exactly match what you registered in your cTrader App's web interface.

### 3. Run the built-in server

```bash
ctrader-server
```

Open `http://localhost:3300` → click **Connect** → authorize your cTrader accounts → the server automatically persists tokens and opens shared WebSocket connections for **all your demo and live accounts**.

All trading events (ticks, bars, executions, margin updates) stream out in real time on `ws://localhost:3300/ws/events`.

---

## Use as a Library

### Client-only: multi-account trading from Python

```python
import asyncio
from ctrader_openapi import CTraderHub

async def main():
    hub = CTraderHub(
        client_id="your-app-id",
        client_secret="your-app-secret",
    )

    # Add accounts (tokens obtained via OAuth or passed directly)
    await hub.add_account(
        account_id=45020829,
        access_token="...",
        is_live=False,
    )
    await hub.add_account(
        account_id=46522557,
        access_token="...",
        is_live=True,
    )

    # Connect shared demo + live sockets
    await hub.connect_all()

    # Subscribe to real-time ticks
    await hub.subscribe_spots(45020829, [1, 2, 3], is_live=False)

    # Listen to ALL events (fills, ticks, margin, disconnects...)
    hub.on_event(lambda evt: print(evt.event_type, evt.account_id, evt.payload))

    # Trade across accounts
    await hub.send_order(
        account_id=45020829,
        symbol_id=1,
        trade_side="BUY",
        volume_lots=0.01,
        order_type="MARKET",
        is_live=False,
    )

    # Keep running
    await asyncio.Event().wait()

asyncio.run(main())
```

### Embed the server in your own app

```python
from aiohttp import web
from ctrader_openapi.server import create_server_app

app = create_server_app(
    client_id="your-app-id",
    client_secret="your-app-secret",
    redirect_uri="http://localhost:3300/callback",
    token_store_path="./tokens.json",
)
web.run_app(app, host="localhost", port=3300)
```

### Programmatic REST / WebSocket API

Once the server is running:

| Endpoint | Method | Description |
|----------|--------|-------------|
| `/` | GET | Dashboard HTML |
| `/api/connect` | GET | Start OAuth flow |
| `/callback` | GET | OAuth callback (registered in cTrader app) |
| `/api/accounts` | POST | Refresh / list accounts for a token |
| `/api/connect-all` | POST | Open shared connections & auth all saved accounts |
| `/api/trade` | POST | Place orders (`account_ids`: "all" or list) |
| `/api/subscribe-spots` | POST | Subscribe to spot ticks |
| `/api/status` | GET | Saved accounts & connection status |
| `/api/accounts-saved` | GET | List saved account metadata |
| `/api/accounts/{id}` | DELETE | Remove an account |
| `/api/data` | POST | Full snapshot (balance, positions, orders, deals) |
| `/api/market-data/ticks` | GET | Historical ticks (JSON/CSV) |
| `/api/market-data/bars` | GET | OHLCV bars (JSON/CSV) |
| `/api/market-data/book` | GET | Order book snapshot |
| `/api/market-data/price` | GET | Current price (live or stored) |
| `/api/market-data/depth` | GET | Depth events |
| `/api/market-data/indicators` | GET | Compute indicators (SMA, EMA, RSI, etc.) |
| `/api/market-data/analysis` | GET | Spread & volatility analysis |
| `/api/market-data/prune` | POST | Prune old market data |
| `/ws/events` | WS | Real-time JSON event stream for ALL accounts |
| `/health` | GET | Health check with connection + position + order counts |
| `/metrics` | GET | Prometheus-compatible metrics |

#### WebSocket event format

```json
{
  "type": "SPOT",
  "environment": "demo",
  "accountId": 45020829,
  "timestamp": 1719823456.789,
  "data": {
    "symbolId": 1,
    "symbolName": "EURUSD",
    "bid": 1.08542,
    "ask": 1.08545
  }
}
```

Event types emitted:
- `SPOT`, `BAR`, `DEPTH` — market data
- `EXECUTION` — order fills, position opens/closes
- `ORDER_ERROR` — order rejections
- `TRADER_UPDATE` — balance, equity, margin, free margin
- `MARGIN` — per-position margin changes
- `ACCOUNT_AUTH`, `ACCOUNT_DISCONNECT`, `TOKEN_INVALIDATED` — lifecycle

---

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                    Your Trading Application                  │
│  ┌─────────────┐  ┌─────────────┐  ┌─────────────────────┐  │
│  │  Strategy   │  │   REST API  │  │  WS Consumer        │  │
│  │  (Python)   │  │  (your own) │  │  (real-time events) │  │
│  └──────┬──────┘  └──────┬──────┘  └──────────┬──────────┘  │
│         └─────────────────┴────────────────────┘             │
│                           │                                  │
│                    ┌──────┴──────┐                           │
│                    │  CTraderHub │  ← high-level façade      │
│                    │  (this pkg) │                           │
│                    └──────┬──────┘                           │
│                           │                                  │
│         ┌─────────────────┼─────────────────┐                │
│         ▼                 ▼                 ▼                │
│  ┌────────────┐   ┌──────────────┐   ┌──────────────┐       │
│  │  Account   │   │  MultiAccount│   │   Event      │       │
│  │   Store    │   │   Manager    │   │    Bus       │       │
│  │  (tokens)  │   │ (demo+live)  │   │ (fan-out)    │       │
│  └────────────┘   └──────┬───────┘   └──────────────┘       │
│                          │                                   │
│         ┌────────────────┼────────────────┐                  │
│         ▼                ▼                ▼                  │
│  ┌────────────┐  ┌────────────┐  ┌────────────┐             │
│  │ Transport  │  │  Protocol  │  │ Execution  │             │
│  │ (TCP/WS)   │  │(protobuf)  │  │ (orders)   │             │
│  └────────────┘  └────────────┘  └────────────┘             │
│         │                                              │      │
│         └────────────────────┬─────────────────────────┘      │
│                              ▼                                │
│  ┌─────────────────────────────────────────────────────────┐  │
│  │  Market Data Layer (SQLite + Real-time + Indicators)   │  │
│  │  ┌────────────┐ ┌────────────┐ ┌────────────────────┐  │  │
│  │  │  Store     │ │  Stream    │ │  Query Service     │  │  │
│  │  │ (ticks,    │ │ (replay →  │ │ (REST / indicators)│  │  │
│  │  │  bars,     │ │  live tail)│ │                    │  │  │
│  │  │  depth)    │ │            │ │                    │  │  │
│  │  └────────────┘ └────────────┘ └────────────────────┘  │  │
│  └─────────────────────────────────────────────────────────┘  │
│                              ▼                                │
│                    demo.ctraderapi.com                        │
│                    live.ctraderapi.com                        │
└─────────────────────────────────────────────────────────────┘
```

---

## OAuth Setup

1. Go to [cTrader Open API](https://ctrader.com/open-api) → **My Apps** → create an app.
2. Copy the **Client ID** and **Client Secret**.
3. Set **Redirect URI** to exactly what you configure (`http://localhost:3300/callback` by default).
4. Export the three values as environment variables (or pass them to constructors).

---

## API Reference

### `CTraderHub`

High-level façade that wraps the multi-account manager. This is the recommended entry point for most applications.

```python
hub = CTraderHub(client_id, client_secret, transport_type="tcp")

# Accounts
await hub.add_account(account_id, access_token, is_live=False, metadata=None)
await hub.connect_all()
await hub.disconnect_all()

# Market data
await hub.subscribe_spots(account_id, symbol_ids, is_live)
await hub.subscribe_live_bars(account_id, symbol_id, period)
await hub.subscribe_depth(account_id, symbol_ids, is_live)

# Trading
await hub.send_order(account_id, symbol_id, trade_side, volume_lots, order_type="MARKET", is_live=False, **kwargs)
await hub.close_position(account_id, position_id, symbol_id, volume_lots=None, is_live=False)
await hub.cancel_order(account_id, order_id, is_live=False)
await hub.amend_position_sltp(account_id, position_id, stop_loss=None, take_profit=None, is_live=False)

# Events
hub.on_event(handler)          # all StreamEvents
hub.on_execution(handler)      # ExecutionEvent only
hub.on_tick(handler)           # SpotTick only
```

### `MultiAccountSessionManager`

Low-level manager owning one shared connection per environment (demo / live). Use this directly if you need fine-grained control.

### `CTraderSession`

Single-account session orchestrator. Use this for simple one-account bots.

### `create_server_app(...)`

Factory for the built-in `aiohttp.web.Application` with dashboard, REST API, OAuth callback, and WebSocket gateway.

---

## Token Storage

Tokens are persisted in a JSON file (default: `tokens.json` in the working directory). Each record contains:

- `access_token` — OAuth access token
- `refresh_token` — OAuth refresh token
- `expires_at` — Unix timestamp
- `brokerName`, `depositCurrency`, `leverage`, etc.

## Token Storage Backends

Three backends are available, chosen via `CTRADER_TOKEN_STORE_TYPE` (or passed directly):

| Backend | Env value | File | Tokens at rest | Best for |
|---------|-----------|------|----------------|----------|
| **Plain JSON** | `json` | `tokens.json` | Plaintext | Development |
| **Encrypted JSON** | `encrypted_json` | `tokens.json` | Fernet-AES-256 | Single-node production |
| **SQLite** | `sqlite` | `tokens.db` | Plaintext in DB | Structured / queryable |

### Plain JSON (default)

```bash
export CTRADER_TOKEN_STORE_TYPE=json
export CTRADER_TOKEN_STORE_PATH=tokens.json
```

### Encrypted JSON

Requires `cryptography` (included in `[auth]`):

```bash
pip install "ctrader-openapi[auth]"

export CTRADER_TOKEN_STORE_TYPE=encrypted_json
export CTRADER_TOKEN_ENCRYPTION_KEY="your_long_secret_phrase_here"
export CTRADER_TOKEN_STORE_PATH=tokens.json
```

The entire JSON blob is encrypted with Fernet (AES-128-CBC + HMAC). The key is derived deterministically from your passphrase via SHA-256, so any string works.

**Warning:** If you lose the encryption key, stored tokens are unrecoverable.

### SQLite

```bash
export CTRADER_TOKEN_STORE_TYPE=sqlite
export CTRADER_TOKEN_STORE_PATH=tokens.db
```

Each account gets its own row with dedicated columns for tokens plus a JSON metadata blob. The file is queryable with standard SQLite tools.

### Programmatic selection

```python
from ctrader_openapi.server import AccountStore

# Auto-detects backend from env
store = AccountStore("/opt/ctrader/tokens.db")

# Or force a specific backend
from ctrader_openapi.server.token_store import SqliteTokenStore
store = AccountStore(store=SqliteTokenStore("/opt/ctrader/tokens.db"))
```

---

## Development

```bash
git clone https://github.com/mrme000m/ctrader-evo0.git
cd ctrader-evo0
pip install -e ".[dev]"

# Run tests
pytest -m "not integration"

# Lint
ruff check .
mypy ctrader_openapi
```

---

## License

MIT
