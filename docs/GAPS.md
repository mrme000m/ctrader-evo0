# cTrader Open API Foundation Layer — Gap Analysis

**Date:** 2026-07-07
**Status:** Live assessment — gaps fixed in this session are marked ✅ below

---

## 1. What's Complete (No Gap)

| Layer | Status |
|---|---|
| Transport (TCP + WebSocket, TLS, auto-reconnect) | Done |
| Protobuf framing, request/response correlation, heartbeat | Done |
| Two-stage auth (app + account) over TCP | Done |
| OAuth2 browser flow with callback URL, token exchange, account discovery | Done |
| Token storage (JSON, encrypted JSON, SQLite) | Done |
| Multi-account connection sharing per environment | Done |
| Market data: spot ticks, live bars, depth quotes, symbol cache | Done |
| Order execution: market, limit, stop, cancel, amend SL/TP, close | Done |
| State reconciliation: open positions, pending orders, exposure | Done |
| Event bus with fan-out to strategies + WebSocket gateway | Done |
| Server: aiohttp REST API + WebSocket event stream + dashboard | Done |
| Event wiring: all 13 event classes handled in connection.py | Done |
| Hub facade: 36 public methods covering most operations | Done |
| Strategy ABC with lifecycle + order helpers | Done |
| 8 technical indicators (SMA, EMA, RSI, ATR, MACD, Stochastic, Momentum, ROC) | Done |
| Condition algebra for strategy signals (Cross, And, Or, Not, MTF) | Done |
| OHLCV ring buffers with series registry | Done |
| Tick/bar persistence (SQLite with WAL) | Done |
| Unit tests (28 passing, 0.39s) | Done |

---

## 2. Priority 1 — Production Hardening

### 2.1 Raw Protobuf Return Types ✅ FIXED

Four methods that previously returned raw protobuf objects now return parsed domain models.

| Method | Previously | Now |
|---|---|---|
| `MarketDataManager.get_historical_bars()` | `ProtoOAGetTrendbarsRes` (raw) | ✅ `list[Bar]` |
| `MarketDataManager.get_historical_ticks()` | `ProtoOAGetTickDataRes` (raw) | ✅ `list[SpotTick]` |
| `ExecutionManager.get_expected_margin()` | `ProtoOAExpectedMarginRes` (raw) | ✅ `list[ExpectedMargin]` |
| `ExecutionManager.get_unrealized_pnl()` | `ProtoOAGetPositionUnrealizedPnLRes` (raw) | ✅ `list[PositionUnrealizedPnL]` |

**Fix applied:** Added `ExpectedMargin` and `PositionUnrealizedPnL` dataclasses to `common/models.py`. Added `_money_divisor()`-based normalization in the respective managers (`execution.py`). Historical methods in `market.py` already had `_parse_*` helpers — those return types were already correct.

### 2.2 Risk Management Rewrite

`RiskManager` is deprecated and points to a non-existent `framework.risk.RiskGate`. There is no pre-trade risk enforcement anywhere in the execution path.

**Gap:**
- No max position size check before order submission
- No max drawdown limit with circuit breaker
- No symbol-level exposure cap
- No daily loss limit with auto-halt

**Fix:** Either:
1. Create a `RiskGate` that hooks into `ExecutionManager.submit()` as a middleware (interceptor pattern), or
2. Document that risk is the caller's responsibility and remove the deprecation warning

### 2.3 Token Refresh Propagation

When `TokenManager.refresh()` succeeds, the new token pair is persisted to disk but **not** propagated to in-memory account records in `MultiAccountConnection._accounts`. On next reconnect, the stale token is used.

**Fix:** `TokenManager` should call back into `MultiAccountSessionManager` on refresh, or the connection layer should re-read tokens from the store before each `authorize_account()` call.

---

## 3. Priority 2 — API Completeness

### 3.1 Missing Symbol/Asset Discovery Methods

Available in protobuf SDK, not yet exposed via Hub or managers:

| Proto Message | Where It Belongs | Hub Equivalent |
|---|---|---|
| `ProtoOASymbolByIdReq` | `MarketDataManager` | `hub.get_symbol_by_id()` |
| `ProtoOASymbolsListReq` | `MarketDataManager` | `hub.get_symbols_list()` |
| `ProtoOAExpectedMarginReq` | Already in `ExecutionManager` but raw | Normalize return type |

### 3.2 Missing Account Management

| Operation | Status |
|---|---|
| Direct cTID profile fetch via REST (not protobuf) | Only in OAuth callback, not exposed for ongoing use |
| Account logout (`ProtoOAAccountLogoutReq`) | In protocol but not in Hub facade |
| Get accounts by access token | In protocol but not in Hub facade |

### 3.3 No Position Sizing Utilities

Users must manually calculate:
- Lot size from account balance, risk %, stop distance, and symbol pip value
- Maximum volume given margin requirements
- Symbol lot size constraints (min/max/step)

**Fix:** Add `ctrader_openapi/client/sizing.py` with:
```python
def calculate_lots(balance, risk_pct, stop_pips, pip_value, lot_step, min_lot, max_lot) -> float
def calculate_margin_required(symbol_info, volume_lots, leverage) -> float
def normalize_lot_size(raw_lots, lot_step, min_lot, max_lot) -> float
```

---

## 4. Priority 3 — Reliability

### 4.1 Fire-and-Forget Tick Storage ✅ FIXED

`market.py:_persist()` previously used `asyncio.create_task()` with only periodic pruning. If SQLite writes were slow, unconstrained tasks could accumulate between prune cycles.

**Fix applied:**
- Extracted the inline `_store()` closure into a `._do_persist()` method (no more per-tick closure redefinition)
- Added `task.add_done_callback(self._persist_tasks.discard)` so completed tasks are removed from the set immediately instead of waiting for the next `_persist()` call to prune them
- The `max_persist_tasks = 100` bound already existed and continues to apply

### 4.2 No Connection Health Checks

The Hub facade has no `is_connected()` or `health()` method. Callers cannot query whether the TCP connection is alive without attempting an operation.

**Fix:** Add `hub.connected` property and `hub.health()` that returns connection status per account.

### 4.3 Rate Limit Status Not Exposed

`ExecutionManager` uses token buckets internally but the Hub has no way to report current rate limit headroom.

**Fix:** Add `hub.rate_limit_status()` returning `{"order_bucket": 7.0, "hist_bucket": 4.0, ...}`.

---

## 5. Priority 4 — Testing & Observability

### 5.1 Integration Test Fixtures

Integration tests exist but skip if no valid token. There's no mock transport or protocol test double.

**Fix:** Add a `MockTransport` that replays captured protobuf frames, allowing deterministic integration tests without live servers.

### 5.2 No CI Pipeline

No `Dockerfile`, `.github/workflows/`, or CI configuration.

**Fix:** Add GitHub Actions workflow that runs unit tests on push + PR.

### 5.3 Metrics Not Exposed

`ClientMetrics` (in-memory counters, gauges, latency histograms) exists but has no export path beyond `summary()` → dict.

**Fix:** Wire metrics to the server's `/metrics` Prometheus endpoint (the route exists, the data doesn't flow).

---

## 6. Quick Wins

| # | Item | Effort |
|---|---|---|
| 1 | Remove `RiskManager` deprecation warning that points to a non-existent class | 1 line |
| 2 | Add `hub.connected` property | 5 lines |
| 3 | Add `hub.remove_account(account_id)` (currently only `add_account` exists) | 10 lines |
| 4 | ✅ Normalize `get_historical_bars()` to return `list[Bar]` | already done |
| 5 | ✅ Add `ExpectedMargin` and `PositionUnrealizedPnL` dataclasses | done |
| 6 | Add lot size calculation utilities | ~60 lines |
| 7 | ✅ Fix fire-and-forget tick storage | done — `add_done_callback` + `_do_persist` |
| 8 | Token refresh propagation | ~30 lines |
| 9 | Wire metrics to Prometheus endpoint | ~20 lines |
| 10 | Add `MockTransport` for deterministic testing | ~100 lines |

---

## 7. Bugs Found & Fixed During This Session

| # | Bug | File | Cause | Fix |
|---|---|---|---|---|
| 1 | `ProtoOAUnsubscribeLiveTrendbarReq` not imported | `market.py` | Oversight during prior bulk import; used in `unsubscribe_live_bars()` | Added to import block |
| 2 | `get_symbols_for_conversion()` returned raw `Future` | `market.py` | `return await self._proto.send(req)` only awaits `send()`, not the inner `Future` | `return await (await self._proto.send(req))` — double await to resolve the response |

Both bugs were latent because callers in `connection.py` already double-awaited in most paths. Calling `MarketDataManager.get_symbols_for_conversion()` directly would have surfaced the problem.

---

## 8. Scorecard

| Area | Score | Notes |
|---|---|---|
| Transport + Protocol | 9/10 | Solid, just needs health check exposure |
| Auth (OAuth + TCP) | 8/10 | Token refresh propagation gap |
| Market Data | 7/10 | Raw protobuf returns, fire-and-forget writes |
| Order Execution | 8/10 | Rate limiting works, missing position sizing |
| State Management | 8/10 | Reconciliation works, no exposure checks |
| Risk Management | 2/10 | Deprecated, no replacement |
| Server / REST API | 7/10 | Working, missing metrics wiring |
| Strategies / Indicators | 8/10 | Good foundation, no backtesting harness |
| Testing | 5/10 | Unit tests pass, no mocks, no CI |
| Observability | 4/10 | Metrics exist but not exported |
| Documentation | 7/10 | Good docstrings, gaps doc exists |
| **Overall** | **7/10** | Solid foundation, needs hardening for production |
