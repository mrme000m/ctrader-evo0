# cTrader Open API — Completeness & Correctness Audit

**Date:** 2026-07-07  
**Reference:** https://help.ctrader.com/open-api/ (messages page scraped live)  
**Codebase version:** 2.0.0

---

## 1. Executive Summary

The codebase provides a solid async foundation (transport, protocol, execution, market data) but is **incomplete against the official cTrader Open API message reference**. Out of ~143 ProtoOA message/model classes documented, only **55 are imported/exposed** in `messages.py`. Many important request/response pairs, events, and model types are missing, which limits users from accessing core API features such as cash-flow history, asset lists, symbol categories, deal/position/order detail lookups, margin call management, and dynamic leverage queries.

Additionally, there are **typos in docstrings**, **missing event handlers** for server-pushed events, **no test suite**, and **missing REST endpoints** in the built-in server.

---

## 2. Issues & Incompleteness

### 2.1 Typos / Factual Errors

| Location | Issue | Correct |
|----------|-------|---------|
| `client/state.py` line 10, 72 | Docstring references `ProtoOAGetReconcileReq` / `ProtoOAGetReconcileRes` | `ProtoOAReconcileReq` / `ProtoOAReconcileRes` |
| `client/protocol.py` line ~250 | `_try_extract_error` uses string type-name comparison (`type_name == "ProtoOAErrorRes"`) instead of `isinstance`. Fragile if protobuf compiler renames classes or generates aliases. | Use `isinstance(domain_obj, ProtoOAErrorRes)` (requires importing the class) |

### 2.2 Missing Protobuf Message Imports

The official docs list **143 ProtoOA classes**. `ctrader_openapi/client/messages.py` only imports **55**, leaving **88 classes unimported**.

#### Missing Request Classes (12)
```
ProtoOAAccountLogoutRes
ProtoOAAssetClassListReq
ProtoOAAssetListReq
ProtoOACashFlowHistoryListReq
ProtoOADealListByPositionIdReq
ProtoOADealOffsetListReq
ProtoOAGetCtidProfileByTokenReq
ProtoOAGetDynamicLeverageByIDReq
ProtoOAMarginCallListReq
ProtoOAMarginCallUpdateReq
ProtoOAOrderListByPositionIdReq
ProtoOASymbolCategoryListReq
ProtoOASymbolsForConversionReq
```

#### Missing Response Classes (27)
```
ProtoOAAccountLogoutRes
ProtoOAAssetClassListRes
ProtoOAAssetListRes
ProtoOACashFlowHistoryListRes
ProtoOADealListByPositionIdRes
ProtoOADealOffsetListRes
ProtoOAExpectedMarginRes
ProtoOAGetAccountListByAccessTokenRes
ProtoOAGetCtidProfileByTokenRes
ProtoOAGetDynamicLeverageByIDRes
ProtoOAGetPositionUnrealizedPnLRes
ProtoOAGetTickDataRes
ProtoOAGetTrendbarsRes
ProtoOAMarginCallListRes
ProtoOAMarginCallUpdateRes
ProtoOAOrderListByPositionIdRes
ProtoOARefreshTokenRes
ProtoOASubscribeDepthQuotesRes
ProtoOASubscribeLiveTrendbarRes
ProtoOASubscribeSpotsRes
ProtoOASymbolByIdRes
ProtoOASymbolCategoryListRes
ProtoOASymbolsForConversionRes
ProtoOASymbolsListRes
ProtoOAUnsubscribeDepthQuotesRes
ProtoOAUnsubscribeLiveTrendbarRes
ProtoOAUnsubscribeSpotsRes
```

#### Missing Event Classes (2)
```
ProtoOAMarginCallTriggerEvent   — fired when margin level reaches threshold
ProtoOAMarginCallUpdateEvent    — fired when margin call config changes
```

#### Missing Model / Data Classes (28)
These are needed to inspect fields inside responses (e.g., `order`, `position`, `deal`, `symbol`, `trader`, etc.).
```
ProtoOAAccessRights, ProtoOAAccountType, ProtoOAArchivedSymbol,
ProtoOAAsset, ProtoOAAssetClass, ProtoOABonusDepositWithdraw,
ProtoOAChangeBalanceType, ProtoOAChangeBonusType, ProtoOAClientPermissionScope,
ProtoOAClosePositionDetail, ProtoOACommissionType, ProtoOACtidProfile,
ProtoOACtidTraderAccount, ProtoOADayOfWeek, ProtoOADeal, ProtoOADealOffset,
ProtoOADepositWithdraw, ProtoOADepthQuote, ProtoOADynamicLeverage,
ProtoOADynamicLeverageTier, ProtoOAErrorCode, ProtoOAExpectedMargin,
ProtoOAHoliday, ProtoOAInterval, ProtoOALightSymbol,
ProtoOALimitedRiskMarginCalculationStrategy, ProtoOAMarginCall,
ProtoOAMinCommissionType, ProtoOANotificationType, ProtoOAOrder,
ProtoOAOrderTriggerMethod, ProtoOAPayloadType, ProtoOAPosition,
ProtoOAPositionStatus, ProtoOAPositionUnrealizedPnL, ProtoOAQuoteType,
ProtoOAStopOutStrategy, ProtoOASwapCalculationType, ProtoOASymbol,
ProtoOASymbolCategory, ProtoOASymbolDistanceType, ProtoOATickData,
ProtoOATotalMarginCalculationType, ProtoOATradeData, ProtoOATrader,
ProtoOATradingMode, ProtoOATrendbar
```

> **Impact:** Users cannot access cash-flow history, asset lists, symbol categories, deal offsets, per-position deal lists, per-position order lists, dynamic leverage, margin call thresholds, or cTID profile data without manually importing from the raw SDK.

### 2.3 Missing Event Handlers / Wiring

In `client/connection.py` `_register_handlers()`, the following events are **imported but never subscribed** (or entirely missing):

| Event | Status | Note |
|-------|--------|------|
| `ProtoOATrailingSLChangedEvent` | Registered in `MESSAGE_REGISTRY` ✅ | **NOT wired** in `connection.py` `_register_handlers()` |
| `ProtoOAMarginCallTriggerEvent` | Not imported anywhere ❌ | No handler, no emission |
| `ProtoOAMarginCallUpdateEvent` | Not imported anywhere ❌ | No handler, no emission |

Result: trailing-stop-loss changes and margin-call events silently disappear from the event bus.

### 2.4 Missing High-Level API Methods

The following documented API operations have **no helper method** in `ExecutionManager`, `MarketDataManager`, `CTraderProtocolClient`, or `CTraderHub`:

| Feature | Missing Request(s) | Where it should live |
|---------|-------------------|---------------------|
| Cash-flow history (deposits/withdrawals) | `ProtoOACashFlowHistoryListReq` | `ExecutionManager` or new `AccountManager` |
| Asset list | `ProtoOAAssetListReq` | `MarketDataManager` |
| Asset class list | `ProtoOAAssetClassListReq` | `MarketDataManager` |
| Symbol category list | `ProtoOASymbolCategoryListReq` | `MarketDataManager` |
| Symbol conversion lookup | `ProtoOASymbolsForConversionReq` | `MarketDataManager` |
| Deal list by position | `ProtoOADealListByPositionIdReq` | `ExecutionManager` |
| Order list by position | `ProtoOAOrderListByPositionIdReq` | `ExecutionManager` |
| Deal offset list | `ProtoOADealOffsetListReq` | `ExecutionManager` |
| Get cTID profile | `ProtoOAGetCtidProfileByTokenReq` | `CTraderProtocolClient` |
| Dynamic leverage by ID | `ProtoOAGetDynamicLeverageByIDReq` | `MarketDataManager` |
| Margin call list / update | `ProtoOAMarginCallListReq`, `ProtoOAMarginCallUpdateReq` | `ExecutionManager` or `AccountManager` |
| Account logout | `ProtoOAAccountLogoutReq` exists but only in `protocol.py` | `CTraderHub` / `MultiAccountConnection` |

Additionally, the following methods **return raw protobuf** instead of parsed domain models:
- `MarketDataManager.get_historical_bars()` → returns `ProtoOAGetTrendbarsRes` (raw)
- `MarketDataManager.get_historical_ticks()` → returns `ProtoOAGetTickDataRes` (raw)
- `ExecutionManager.get_expected_margin()` → returns `ProtoOAExpectedMarginRes` (raw)
- `ExecutionManager.get_unrealized_pnl()` → returns `ProtoOAGetPositionUnrealizedPnLRes` (raw)

### 2.5 Missing REST Server Endpoints

The built-in server (`server/rest.py`) exposes:
- `/api/trade` — place orders
- `/api/subscribe-spots` — subscribe to spots
- `/api/data` — full snapshot

But is **missing** endpoints for:
- Historical bars / tick data
- Deal lists, order lists, position lists
- Symbol lists / categories / assets
- Margin call queries
- Cash flow history
- Expected margin calculator

### 2.6 No Test Suite

```bash
find /Volumes/ExMac/code/ctrader/v0 -name "test*.py" -o -name "*_test.py"
# → no results
```

Zero unit tests, zero integration tests, zero fixtures. This is a high-risk gap for a trading library.

### 2.7 Redundancies

1. **`common/enums.py` re-wraps all protobuf enums** — This is useful for type safety, but `OrderType` does not expose `STOP_LOSS_TAKE_PROFIT` or `MARKET_RANGE` in all contexts even though the enum supports them. The `TrendbarPeriod` enum is also missing `MN1` handling in docs (but code has it — fine).

2. **`OrderRequest.__post_init__` upper-cases** `order_type` and `trade_side`, but `ExecutionManager.submit` also relies on `OrderType(req.order_type).to_proto()` which will crash if an unknown string is passed. No graceful fallback.

3. **`session.py` vs `connection.py`** — `CTraderSession` manually wires transport + protocol + market data + execution, duplicating the setup logic that's already in `ConnectionOrchestrator`. This is intentional (single-account vs multi-account) but adds maintenance surface area.

### 2.8 Unused / Inefficient Patterns

- **`ProtoOAReconcileReq` import in `execution.py`** — Used only for `get_position_volume_lots()`. This method does a full reconcile just to read one position's volume; cTrader provides no direct "get position by ID" request, but the code could cache the last reconcile result instead of re-requesting.

- **Fire-and-forget storage in `market.py`** — `_persist()` uses `asyncio.create_task()` without tracking the task. If SQLite is slow, hundreds of unconstrained tasks can accumulate ("task explosion"). Consider using a bounded queue + worker pattern.

---

## 3. Severity Matrix

| # | Issue | Severity |
|---|-------|----------|
| 1 | Missing 88 ProtoOA classes (requests, responses, models, events) | **High** |
| 2 | Missing event handlers (MarginCallTriggerEvent, MarginCallUpdateEvent, TrailingSLChangedEvent) | **High** |
| 3 | No test suite | **High** |
| 4 | Raw protobuf returned from historical/query methods instead of domain models | **Medium** |
| 5 | Missing REST endpoints for history, assets, categories, margin calls | **Medium** |
| 6 | Typos in docstrings (`ProtoOAGetReconcileReq`) | **Low** |
| 7 | `_try_extract_error` string comparison fragility | **Low** |
| 8 | Fire-and-forget tick storage task explosion risk | **Low** |

---

## 4. Recommended Fix Priority

### Priority 1 — Critical Gaps
1. **Import all missing ProtoOA classes** into `messages.py` and `__all__`.
2. **Add missing event registrations** in `connection.py`:
   - `ProtoOAMarginCallTriggerEvent`
   - `ProtoOAMarginCallUpdateEvent`
   - `ProtoOATrailingSLChangedEvent`
3. **Add high-level client methods** for:
   - Cash flow history
   - Asset / asset-class / symbol-category lists
   - Deal list by position ID
   - Order list by position ID
   - Deal offset list
   - Margin call list / update
   - Dynamic leverage query
   - cTID profile lookup
4. **Add a pytest test suite** (even basic smoke tests for protocol framing, rate limiting, and model parsing).

### Priority 2 — API Completeness
5. Add parsed return types for `get_historical_bars`, `get_historical_ticks`, `get_expected_margin`, `get_unrealized_pnl`.
6. Add missing REST endpoints in `server/rest.py`.
7. Fix the `state.py` docstring typo.

### Priority 3 — Polish
8. Replace `_try_extract_error` string comparison with `isinstance`.
9. Consider a bounded `asyncio.Queue` for tick persistence instead of unconstrained `create_task`.
10. Document the MESSAGE_REGISTRY so users know which events are supported.

---

## 5. Quick Cross-Reference: Official Messages vs Codebase

| Category | Docs Count | Codebase Count | Gap |
|----------|-----------|----------------|-----|
| Requests | ~45 | ~20 | 25 missing |
| Responses | ~45 | ~18 | 27 missing |
| Events | ~15 | ~11 | 4 missing |
| Models | ~38 | ~6 | 32 missing |
| **Total** | **~143** | **~55** | **~88 missing** |

---

*End of audit report.*
