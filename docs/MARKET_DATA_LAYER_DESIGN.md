# Market Data & Indicators Layer — Design Document

> **Status:** Implemented  
> **Date:** 2026-07-08  
> **Last updated:** 2026-07-08 (consolidation review)  
> **Scope:** `ctrader_openapi/storage/`, `ctrader_openapi/market_data/`

---

## 1. Executive Summary

This document designs a complete market data storage, streaming, and analysis layer
built on **SQLite** that sits between the existing `MarketDataManager` (protobuf → domain
models) and the server's REST/WebSocket surface.

The layer provides:

1. **Persistent storage** — tick, bar (OHLCV), and order book (depth) data in a single
   SQLite database with WAL mode, batched writes, and time-based retention pruning.
2. **Snapshot serving** — point-in-time queries for current order book state, latest
   tick, latest bar, and historical ranges.
3. **Streaming** — real-time tail/stream mode via the existing `AsyncEventBus` and
   WebSocket gateway, plus Server-Sent Events (SSE) for HTTP consumers.
4. **Templated output** — pluggable formatters that render stored data as JSON, CSV,
   or structured analysis reports (spread analysis, volatility, indicator dashboards).
5. **Indicator computation** — on-demand and cached indicator values computed over
   stored data, extending the existing `client/indicators.py` module.

---

## 2. Current State Analysis

### What exists today

| Component | Location | Status |
|-----------|----------|--------|
| `TickStore` (abstract) | `storage/tick_store.py` | ✅ Clean interface |
| `SQLiteTickStore` | `storage/sqlite_store.py` | ⚠️ **Deprecated** — emits `DeprecationWarning`; use `MarketDataStore` |
| `NoOpTickStore` | `storage/noop_store.py` | ✅ Safe default |
| `aggregate_ticks_to_bars` | `storage/aggregator.py` | ✅ Canonical tick→Bar + Bar→Bar |
| `OHLCVSeries` | `client/series.py` | ✅ Numpy ring buffer |
| Indicators (SMA/EMA/RSI/ATR/MACD/Stoch/Momentum) | `client/indicators.py` | ✅ Pure functions (scalar return) |
| Condition algebra | `client/indicators.py` | ✅ Composable signals |
| `AsyncEventBus` | `client/events.py` | ✅ Fan-out dispatch |
| `MarketDataManager` | `client/market.py` | ✅ Subscribe + normalize |
| `MarketDataStore` | `market_data/store.py` | ✅ Batched SQLite writer (production) |
| `DataQueryService` | `market_data/query.py` | ✅ Read facade |
| `MarketDataStream` | `market_data/stream.py` | ✅ Replay + live tail |
| `IndicatorService` | `market_data/indicators.py` | ✅ Cached computation |
| Formatters | `market_data/formatters.py` | ✅ JSON + CSV |
| REST endpoints | `market_data/routes.py` | ✅ 12 endpoints |
| WebSocket gateway | `server/gateway.py` | ✅ Real-time event fan-out |

### Gaps this design fills

| Gap | Impact | Status |
|-----|--------|--------|
| **Per-row commits** in SQLiteTickStore | ~100× slower than batched writes at tick frequency | ✅ `MarketDataStore` batched writes |
| **No order book snapshot** | Cannot reconstruct current book state from storage | ✅ `OrderBookBuilder` + `book_snapshots` table |
| **No historical query layer** | REST endpoints proxy to cTrader, not local DB | ✅ `DataQueryService` + REST routes |
| **No streaming from storage** | Can only stream live; can't replay or tail stored data | ✅ `MarketDataStream` replay + live tail |
| **No templated output** | Raw JSON only; no CSV, no analysis reports | ✅ JSON + CSV formatters |
| **No indicator cache** | Indicators recomputed from scratch every call | ✅ `IndicatorService` with DB cache |
| **No retention policy** | DB grows unbounded | ✅ `RetentionManager` background pruning |
| **DepthQuote missing timestamp** | Stores used `time.time()` instead of event time | ✅ `timestamp_ms` added to model |
| **Duplicate aggregation logic** | `query.py` duplicated `aggregator.py` | ✅ Consolidated to canonical `aggregate_ticks_to_bars` |
| **Redundant `AnalysisReportFormatter`** | No-op subclass of `JSONFormatter` | ✅ Removed |

---

## 3. Architecture Overview

```
┌──────────────────────────────────────────────────────────────────────┐
│                        cTrader OpenAPI (TCP/WS)                      │
│                              │                                       │
│                    ┌─────────┴──────────┐                            │
│                    │  MarketDataManager  │  ← existing: subscribe,   │
│                    │  (client/market.py) │    normalize, emit         │
│                    └─────────┬──────────┘                            │
│                              │ SpotTick / Bar / DepthQuote           │
│                              ▼                                       │
│  ┌───────────────────────────────────────────────────────────────┐   │
│  │              Market Data Layer (NEW)                           │   │
│  │                                                               │   │
│  │  ┌─────────────┐  ┌──────────────┐  ┌─────────────────────┐  │   │
│  │  │  Ingestion   │  │  Query       │  │  Output             │  │   │
│  │  │  Pipeline    │  │  Service     │  │  Formatters         │  │   │
│  │  │             │  │              │  │                     │  │   │
│  │  │ • Batch     │  │ • Snapshot   │  │ • JSON / CSV        │  │   │
│  │  │   writer    │  │ • Range      │  │ • Analysis reports  │  │   │
│  │  │ • Book      │  │ • Tail/stream│  │ • Indicator dash    │  │   │
│  │  │   builder   │  │ • Search     │  │ • Templated HTML    │  │   │
│  │  │ • Aggregator│  │              │  │                     │  │   │
│  │  └──────┬──────┘  └──────┬───────┘  └──────────┬──────────┘  │   │
│  │         │                │                      │             │   │
│  │         ▼                ▼                      ▼             │   │
│  │  ┌─────────────────────────────────────────────────────────┐  │   │
│  │  │              SQLite Database (WAL mode)                  │  │   │
│  │  │                                                         │  │   │
│  │  │  ticks │ bars │ depth_events │ book_snapshots │          │  │   │
│  │  │  indicator_cache │ symbol_registry │ retention_log      │  │   │
│  │  └─────────────────────────────────────────────────────────┘  │   │
│  └───────────────────────────────────────────────────────────────┘   │
│                              │                                       │
│                    ┌─────────┴──────────┐                            │
│                    │   AsyncEventBus     │  ← existing               │
│                    │   + REST + WS + SSE │                            │
│                    └─────────────────────┘                            │
└──────────────────────────────────────────────────────────────────────┘
```

---

## 4. SQLite Schema Design

### 4.1 Connection PRAGMAs

```sql
PRAGMA journal_mode   = WAL;
PRAGMA synchronous    = NORMAL;
PRAGMA cache_size     = -64000;    -- 64 MB page cache
PRAGMA temp_store     = MEMORY;
PRAGMA mmap_size      = 268435456; -- 256 MB memory-mapped I/O
PRAGMA busy_timeout   = 5000;
```

### 4.2 Core Tables

```sql
-- ═══════════════════════════════════════════════════════════════════
-- 1. TICKS — every spot price tick
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS ticks (
    id            INTEGER PRIMARY KEY,           -- rowid alias (no AUTOINCREMENT)
    symbol_id     INTEGER NOT NULL,
    account_id    INTEGER NOT NULL DEFAULT 0,
    timestamp_ms  INTEGER NOT NULL,              -- UTC epoch milliseconds
    bid           REAL    NOT NULL,
    ask           REAL    NOT NULL,
    symbol_name   TEXT
);

CREATE INDEX IF NOT EXISTS idx_ticks_sym_ts
    ON ticks(symbol_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_ticks_acct
    ON ticks(account_id, symbol_id, timestamp_ms);

-- ═══════════════════════════════════════════════════════════════════
-- 2. BARS — OHLCV candles (UPSERT on unique constraint)
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS bars (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    account_id    INTEGER NOT NULL DEFAULT 0,
    period        TEXT    NOT NULL,              -- 'M1','M5','H1','D1',...
    timestamp_ms  INTEGER NOT NULL,              -- bar open time (UTC ms)
    open          REAL    NOT NULL,
    high          REAL    NOT NULL,
    low           REAL    NOT NULL,
    close         REAL    NOT NULL,
    volume        REAL    NOT NULL DEFAULT 0,
    tick_count    INTEGER NOT NULL DEFAULT 0,    -- ticks aggregated into this bar
    symbol_name   TEXT,

    CONSTRAINT uq_bar UNIQUE (symbol_id, period, timestamp_ms)
);

CREATE INDEX IF NOT EXISTS idx_bars_sym_per_ts
    ON bars(symbol_id, period, timestamp_ms);

-- ═══════════════════════════════════════════════════════════════════
-- 3. DEPTH_EVENTS — raw Level-II order book deltas (append-only log)
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS depth_events (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    account_id    INTEGER NOT NULL DEFAULT 0,
    quote_id      INTEGER NOT NULL,              -- cTrader quoteId
    side          TEXT    NOT NULL,              -- 'BID' or 'ASK'
    price         REAL    NOT NULL,
    size          REAL    NOT NULL DEFAULT 0,    -- volume in base units
    timestamp_ms  INTEGER NOT NULL,              -- receive time (UTC ms)
    event_type    TEXT    NOT NULL DEFAULT 'UPSERT'  -- 'UPSERT' or 'DELETE'
);

CREATE INDEX IF NOT EXISTS idx_depth_sym_ts
    ON depth_events(symbol_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_depth_sym_ts_qid
    ON depth_events(symbol_id, timestamp_ms, quote_id);

-- ═══════════════════════════════════════════════════════════════════
-- 4. BOOK_SNAPSHOTS — periodic full order book captures
--    Stored as JSON for flexibility; enables point-in-time replay.
--    Top-of-book columns are kept denormalized so historical spread /
--    depth analysis does not need to parse JSON for every row.
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS book_snapshots (
    id              INTEGER PRIMARY KEY,
    symbol_id       INTEGER NOT NULL,
    account_id      INTEGER NOT NULL DEFAULT 0,
    timestamp_ms    INTEGER NOT NULL,
    bids_json       TEXT    NOT NULL,  -- [[price, size], ...] sorted desc
    asks_json       TEXT    NOT NULL,  -- [[price, size], ...] sorted asc
    best_bid        REAL,              -- top-of-book bid
    best_ask        REAL,              -- top-of-book ask
    spread          REAL,              -- best_ask - best_bid
    total_bid_volume REAL,              -- sum of bid sizes
    total_ask_volume REAL,              -- sum of ask sizes
    depth_levels    INTEGER DEFAULT 0  -- number of levels per side captured
);

CREATE INDEX IF NOT EXISTS idx_book_snap_sym_ts
    ON book_snapshots(symbol_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_book_snap_spread
    ON book_snapshots(symbol_id, timestamp_ms, spread);

-- ═══════════════════════════════════════════════════════════════════
-- 5. INDICATOR_CACHE — precomputed indicator values
-- ═══════════════════════════════════════════════════════════════════
-- params_hash is a stable digest of canonical params_json.  Using raw JSON
-- in the UNIQUE constraint is fragile because {"period":20} and
-- {"period": 20} represent the same params but compare as different strings.
CREATE TABLE IF NOT EXISTS indicator_cache (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    period        TEXT    NOT NULL,
    indicator     TEXT    NOT NULL,              -- 'SMA', 'EMA', 'RSI', 'MACD', ...
    params_json   TEXT    NOT NULL DEFAULT '{}', -- human-readable params
    params_hash   TEXT    NOT NULL,              -- e.g. sha256 of canonical JSON
    timestamp_ms  INTEGER NOT NULL,
    value         REAL,                          -- scalar result (NULL for tuple)
    value_json    TEXT,                          -- JSON for multi-value results
    computed_at   REAL    NOT NULL,

    CONSTRAINT uq_indicator UNIQUE (symbol_id, period, indicator, params_hash, timestamp_ms)
);

CREATE INDEX IF NOT EXISTS idx_ind_cache_lookup
    ON indicator_cache(symbol_id, period, indicator, params_hash, timestamp_ms);

-- ═══════════════════════════════════════════════════════════════════
-- 6. SYMBOL_REGISTRY — metadata + data coverage tracking
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS symbol_registry (
    symbol_id     INTEGER PRIMARY KEY,
    symbol_name   TEXT    NOT NULL,
    digits        INTEGER NOT NULL DEFAULT 5,
    lot_size      INTEGER NOT NULL DEFAULT 100000,
    min_volume    INTEGER NOT NULL DEFAULT 0,
    step_volume   INTEGER NOT NULL DEFAULT 0,
    category      TEXT,
    asset_class   TEXT,
    enabled       INTEGER NOT NULL DEFAULT 1,
    first_tick_ms INTEGER,
    last_tick_ms  INTEGER,
    first_bar_ms  INTEGER,
    last_bar_ms   INTEGER,
    tick_count    INTEGER NOT NULL DEFAULT 0,
    bar_count     INTEGER NOT NULL DEFAULT 0,
    updated_at    REAL    NOT NULL
);

-- ═══════════════════════════════════════════════════════════════════
-- 7. RETENTION_LOG — audit trail for data pruning
-- ═══════════════════════════════════════════════════════════════════
CREATE TABLE IF NOT EXISTS retention_log (
    id            INTEGER PRIMARY KEY,
    table_name    TEXT    NOT NULL,
    deleted_before_ms INTEGER NOT NULL,
    rows_deleted  INTEGER NOT NULL,
    executed_at   REAL    NOT NULL
);
```

### 4.3 Schema Design Rationale

| Decision | Rationale |
|----------|-----------|
| `INTEGER PRIMARY KEY` (no AUTOINCREMENT) | Uses rowid alias — faster, avoids extra index |
| `timestamp_ms` as INTEGER | Millisecond precision, no float rounding, indexable |
| `UNIQUE(symbol_id, period, timestamp_ms)` on bars | UPSERT — live bars update in place as they form |
| `depth_events` as append-only log | Reconstruct book state by replaying; full audit trail |
| `book_snapshots` with JSON columns | Flexible level count; avoids N×2 row explosion per snapshot |
| `indicator_cache` with `params_json` | Same indicator with different params coexists (SMA(20) vs SMA(50)) |
| `symbol_registry` with coverage stats | Fast "what data do I have?" without full table scans |
| WAL + NORMAL sync | Concurrent reads during writes *if using separate reader connections*; ~2× write throughput vs DELETE journal. With the single shared connection used here, reads must take the same lock. |
| 64 MB cache + 256 MB mmap | Hot indexes stay in memory; read-heavy workloads are near-zero cost |

### 4.4 Estimated Storage

| Data type | Rate | Size/row | Per day (1 symbol) | Per year (10 symbols) |
|-----------|------|----------|---------------------|-----------------------|
| Ticks | ~2/sec (Forex) | ~48 B | ~8 MB | ~28 GB |
| Bars M1 | 1/min | ~64 B | ~90 KB | ~320 MB |
| Depth events | ~5/sec | ~56 B | ~24 MB | ~85 GB |
| Book snapshots | 1/10 sec | ~512 B | ~4.3 MB | ~15 GB |

**Default retention policy:** ticks 30d, depth_events 7d, book_snapshots 7d, bars unlimited.

### 4.4 Schema Migrations

Add an unconditional migration bootstrap at schema initialisation time:

```sql
PRAGMA user_version = 1;
```

Every schema change is delivered as an idempotent migration file that checks
``PRAGMA user_version`` before running and updates the version at the end.
Using ``PRAGMA user_version`` avoids ``CREATE TABLE IF NOT EXISTS`` drift and
lets the layer reason about which columns/indexes are present before querying.

## 5. Ingestion Pipeline

### 5.1 MarketDataStore — Batched Writer

The current `SQLiteTickStore` commits per row (~100× overhead at tick frequency).
The new `MarketDataStore` buffers writes and flushes on threshold or timer.

```python
class MarketDataStore(TickStore):
    """High-performance SQLite market data store with batched writes.

    Implements the existing TickStore interface so it drops in as a
    replacement for SQLiteTickStore. All blocking I/O runs via
    asyncio.to_thread().

    A single shared ``sqlite3.Connection`` is used for the lifetime of the
    store. Because ``asyncio.to_thread()`` dispatches onto a
    ``ThreadPoolExecutor`` with multiple worker threads, every database
    access (read or write) is serialized with ``self._db_lock``. Without
    the lock, interleaved ``execute``/``commit`` calls from different threads
    corrupt transactions or raise ``sqlite3.OperationalError``.

    Parameters
    ----------
    path:
        SQLite database file path. ":memory:" for tests.
    flush_interval_ms:
        Maximum time between flushes (default 500ms).
    flush_batch_size:
        Row count that triggers an immediate flush (default 500).
    max_buffer_rows:
        Per-table in-memory buffer hard cap (default 100_000). Excess rows
        are dropped oldest-first (depth) or block briefly (bars) to prevent
        OOM when disk stalls.
    """

    def __init__(
        self,
        path: str | Path = "market_data.db",
        flush_interval_ms: int = 500,
        flush_batch_size: int = 500,
    ) -> None: ...

    # ── Write path (TickStore interface) ────────────────────────

    async def store_tick(self, tick: SpotTick) -> None:
        """Buffer a tick for batch insertion."""

    async def store_bar(self, bar: Bar) -> None:
        """Buffer a bar upsert."""

    async def store_ticks(self, ticks: Sequence[SpotTick]) -> None:
        """Buffer multiple ticks."""

    async def store_bars(self, bars: Sequence[Bar]) -> None:
        """Buffer multiple bar upserts."""

    async def store_depth_quote(self, quote: DepthQuote) -> None:
        """Buffer a depth event."""

    async def store_depth_quotes(self, quotes: Sequence[DepthQuote]) -> None:
        """Buffer multiple depth events."""

    # ── Extended write methods ──────────────────────────────────

    async def store_book_snapshot(
        self,
        symbol_id: int,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
        timestamp_ms: int,
        account_id: int = 0,
    ) -> None:
        """Store a point-in-time order book snapshot."""

    async def flush(self) -> int:
        """Force-flush all pending buffers. Returns total rows written."""

    # ── Read path (TickStore interface) ─────────────────────────

    async def get_ticks(self, symbol_id, from_timestamp_ms, to_timestamp_ms,
                        limit=10_000, account_id=None) -> list[SpotTick]: ...
    async def get_bars(self, symbol_id, period, from_timestamp_ms, to_timestamp_ms,
                       limit=10_000, account_id=None) -> list[Bar]: ...
    async def get_depth_quotes(self, symbol_id, from_timestamp_ms, to_timestamp_ms,
                               limit=10_000, account_id=None) -> list[DepthQuote]: ...

    # ── Extended read methods ───────────────────────────────────

    async def get_latest_tick(self, symbol_id: int) -> SpotTick | None: ...
    async def get_latest_bar(self, symbol_id: int, period: str) -> Bar | None: ...
    async def get_latest_book_snapshot(self, symbol_id: int) -> BookSnapshot | None: ...
    async def get_data_coverage(self, symbol_id: int) -> DataCoverage: ...
    async def get_available_symbols(self) -> list[SymbolRegistryEntry]: ...

    # ── Retention ───────────────────────────────────────────────

    async def prune(self, table: str, older_than_ms: int,
                    max_delete: int = 50_000) -> int: ...
    async def close(self) -> None: ...
```

### 5.2 Write Buffer Internals

```python
@dataclass
class _WriteBuffer:
    """Internal batch buffer for a single table."""
    table: str
    rows: list[tuple]
    sql: str
    max_size: int                         -- rows that trigger immediate flush
    cap_size: int                         -- rows that trigger drop/backpressure
    last_flush_ms: int = 0

    @property
    def is_ready(self) -> bool:
        return len(self.rows) >= self.max_size

    @property
    def is_full(self) -> bool:
        return len(self.rows) >= self.cap_size

    def drain(self) -> list[tuple]:
        rows, self.rows = self.rows, []
        return rows
```

**Flush cycle** (background `asyncio.Task`):

```
every flush_interval_ms (default 500ms):
    BEGIN IMMEDIATE
    for each buffer in [ticks, bars, depth_events, book_snapshots]:
        if buffer.rows:
            executemany(buffer.sql, buffer.drain())
    COMMIT
    update symbol_registry counters in memory
    if counter_age >= 60s:
        persist symbol_registry counters to disk
    passive WAL checkpoint if WAL exceeds threshold
```

Guarantees:
- One transaction per flush — commit cost is paid once, not once per table.
- Counter updates are kept in memory and flushed to `symbol_registry`
  periodically (e.g. every 60s or on store close). Updating the registry row
  on every flush creates a hot contended row.
- `cap_size` prevents unbounded buffer growth when the flush loop stalls.
  Depth buffers drop oldest events; tick/bar buffers block the producer
  briefly because every event may be a new bar.

### 5.3 Order Book Builder

Reconstructs live order book state from the depth event stream:

```python
class OrderBookBuilder:
    """Maintains a live order book from depth event deltas.

    Processes UPSERT and DELETE events to maintain a consistent
    view of the current book. Produces snapshots on demand.
    """

    def __init__(self, symbol_id: int, max_levels: int = 50) -> None:
        self._bids: dict[int, tuple[float, float]] = {}  # quote_id → (price, size)
        self._asks: dict[int, tuple[float, float]] = {}

    def apply_event(self, event: DepthQuote | dict) -> None:
        """Apply a depth event (UPSERT or DELETE) to the book."""
```

**Important — source model mismatch.** The existing `DepthQuote` domain model
now includes `timestamp_ms: int = 0` (added during the consolidation review).
The pipeline stamps `timestamp_ms` from the incoming protobuf message in
`MarketDataManager._on_depth_event`, so the field is populated before storage
or book building. `event_type` is derived at store time: `DELETE` when
`size == 0`, otherwise `UPSERT`.

    def snapshot(self, timestamp_ms: int, account_id: int = 0) -> BookSnapshot:
        """Produce a sorted snapshot of the current book state."""

    @property
    def best_bid(self) -> float | None: ...
    @property
    def best_ask(self) -> float | None: ...
    @property
    def spread(self) -> float | None: ...
    @property
    def mid_price(self) -> float | None: ...
    @property
    def imbalance(self) -> float:
        """(bid_volume - ask_volume) / (bid_volume + ask_volume)"""
```

### 5.4 Integration with Existing MarketDataManager

The existing `MarketDataManager._persist()` already dispatches to a `TickStore`.
`MarketDataStore` implements `TickStore`, so it drops in directly:

```python
# Connection setup:
store = MarketDataStore("market_data.db")
market_data = MarketDataManager(protocol, tick_store=store)

# Wire order book builder via event bus:
book_builder = OrderBookBuilder(symbol_id=1)
bus.subscribe(DepthQuote, book_builder.apply_event)

# Periodic snapshot task:
async def snapshot_loop(store, book_builder, interval_sec=10):
    while True:
        await asyncio.sleep(interval_sec)
        snap = book_builder.snapshot(int(time.time() * 1000))
        await store.store_book_snapshot(
            snap.symbol_id, snap.bids, snap.asks,
            snap.timestamp_ms, snap.account_id,
        )
```

## 6. Query & Snapshot Service

### 6.1 DataQueryService

High-level query facade combining stored data with live in-memory state:

```python
class DataQueryService:
    """Unified query interface over stored and live market data.

    Combines SQLite queries with live state (last tick, current order book)
    for complete point-in-time snapshots.
    """

    def __init__(
        self,
        store: MarketDataStore,
        live_ticks: dict[int, SpotTick],
        live_books: dict[int, OrderBookBuilder],
    ) -> None: ...

    # ── Snapshot queries (current state) ────────────────────────

    async def current_price(self, symbol_id: int) -> PriceSnapshot:
        """Latest tick with spread, mid, and change from session open."""

    async def current_book(self, symbol_id: int) -> BookSnapshot:
        """Live order book from in-memory builder, or latest stored snapshot."""

    async def current_bar(self, symbol_id: int, period: str = "M1") -> Bar | None:
        """Most recent completed bar for the given period."""

    # ── Range queries (historical) ──────────────────────────────

    async def tick_history(self, symbol_id, from_ms, to_ms,
                           limit=10_000) -> list[SpotTick]: ...
    async def bar_history(self, symbol_id, period, from_ms, to_ms,
                          limit=10_000) -> list[Bar]: ...
    async def depth_history(self, symbol_id, from_ms, to_ms,
                            limit=50_000) -> list[DepthEvent]: ...

    # Note on duplication: raw get_ticks / get_bars / get_depth_quotes are
    # owned by MarketDataStore. DataQueryService composes and enriches them;
    # it does not duplicate the primitive read surface.

    # ── Aggregation queries ─────────────────────────────────────

    async def bars_from_ticks(self, symbol_id, period, from_ms, to_ms) -> list[Bar]:
        """Build bars from stored ticks when pre-built bars don't exist."""

    async def vwap(self, symbol_id, from_ms, to_ms) -> float:
        """Volume-weighted average price over tick data."""

    async def tick_statistics(self, symbol_id, from_ms, to_ms) -> TickStatistics:
        """Count, rate, spread stats, price range over a tick range."""

    # ── Coverage queries ────────────────────────────────────────

    async def data_coverage(self, symbol_id: int) -> DataCoverage: ...
    async def available_symbols(self) -> list[SymbolRegistryEntry]: ...
```

### 6.2 Response Models

```python
@dataclass(slots=True)
class PriceSnapshot:
    symbol_id: int
    symbol_name: str
    bid: float
    ask: float
    spread: float
    mid: float
    timestamp_ms: int
    change_from_open: float | None = None
    change_pct: float | None = None

@dataclass(slots=True)
class BookSnapshot:
    symbol_id: int
    timestamp_ms: int
    bids: list[tuple[float, float]]   # [(price, size), ...] sorted desc
    asks: list[tuple[float, float]]   # [(price, size), ...] sorted asc
    spread: float
    mid: float
    depth_levels: int
    total_bid_volume: float
    total_ask_volume: float
    imbalance: float                  # (bid_vol - ask_vol) / (bid_vol + ask_vol)

@dataclass(slots=True)
class TickStatistics:
    symbol_id: int
    from_ms: int
    to_ms: int
    tick_count: int
    ticks_per_second: float
    bid_min: float
    bid_max: float
    bid_mean: float
    ask_min: float
    ask_max: float
    ask_mean: float
    spread_min: float
    spread_max: float
    spread_mean: float
    vwap: float

@dataclass(slots=True)
class DataCoverage:
    symbol_id: int
    symbol_name: str
    tick_range: tuple[int, int] | None
    tick_count: int
    bar_ranges: dict[str, tuple[int, int]]  # period → (first_ms, last_ms)
    bar_counts: dict[str, int]
    depth_range: tuple[int, int] | None
    depth_count: int
    snapshot_count: int

@dataclass(slots=True)
class SymbolRegistryEntry:
    symbol_id: int
    symbol_name: str
    digits: int
    lot_size: int
    category: str | None
    asset_class: str | None
    enabled: bool
    tick_count: int
    bar_count: int
```

## 7. Streaming Layer

### 7.1 MarketDataStream — Replay + Live Tail

```python
class MarketDataStream:
    """Streams market data from storage with optional live tail.

    Supports:
    - Historical replay: read stored data in time order
    - Live tail: after replay, continue with real-time events
    - Filtered: by symbol, data type, time range
    """

    def __init__(self, store: MarketDataStore, bus: AsyncEventBus) -> None: ...

    async def stream_ticks(
        self, symbol_id: int, from_ms: int = 0, to_ms: int = 0,
        tail: bool = False, batch_size: int = 1000,
    ) -> AsyncIterator[SpotTick]:
        """Yield stored ticks in batches, then optionally tail live."""

    async def stream_bars(
        self, symbol_id: int, period: str, from_ms: int = 0, to_ms: int = 0,
        tail: bool = False,
    ) -> AsyncIterator[Bar]:
        """Yield stored bars, then optionally tail live."""

    async def stream_book_updates(
        self, symbol_id: int, from_ms: int = 0, tail: bool = False,
    ) -> AsyncIterator[DepthEvent]:
        """Yield stored depth events, then tail live."""
```

**Implementation pattern:** stored data is read in `batch_size` chunks via
`get_ticks()`. When `tail=True`, the stream must not lose events that arrive
between the last stored row and the live subscription.

Gap-free handoff (⭐ required):

1. Subscribe to the **exact event type** on the ``AsyncEventBus`` into a
   bounded local queue *before* querying storage.
2. Record a high-water mark (the current wall-clock time or the largest
   `id` / `timestamp_ms` seen so far).
3. Replay stored rows with `timestamp_ms <= high_water_mark` (or `id <= mark`).
4. Drain the local queue, discarding events already covered by the replay,
   then yield the remaining queued events.
5. After the queue is empty, install a normal event handler that yields live
   events directly.

Failing to capture step (1) first creates a classic race window in which live
events are lost during the replay tail.

### 7.2 SSE Endpoint (Server-Sent Events)

```
GET /api/market-data/stream?symbol_id=1&types=tick,bar,depth&from=1719820000000&tail=true

Content-Type: text/event-stream

data: {"type":"tick","symbol_id":1,"bid":1.08542,"ask":1.08545,"ts":1719823456789}
data: {"type":"bar","symbol_id":1,"period":"M1","open":1.08540,"high":1.08560,...}
data: {"type":"depth","symbol_id":1,"side":"BID","price":1.08540,"size":100000}
```

### 7.3 WebSocket Replay Extension

The existing `EventGateway` fans out live events. The new layer adds stored
data replay before switching to live:

```json
// Client request:
{"action": "replay", "symbol_id": 1, "type": "ticks",
 "from": 1719820000000, "to": 1719823000000, "tail": true}

// Server response sequence:
{"type": "REPLAY_START", "count": 15234}
{"type": "tick", "symbol_id": 1, "bid": 1.08542, "ask": 1.08545, "ts": 1719820000123}
// ... × 15234 ticks ...
{"type": "REPLAY_END"}
{"type": "tick", "symbol_id": 1, "bid": 1.08550, "ask": 1.08553, "ts": 1719823000456}
// live tail continues...
```

## 8. Indicator Engine

### 8.1 IndicatorService — Cached Computation

```python
class IndicatorService:
    """Computes and caches indicator values over stored bar data.

    Uses the indicator_cache table to avoid recomputation.
    Falls back to live OHLCVSeries for the current (incomplete) bar.
    """

    # ⚠️ Implementation note: the existing Indicator.compute() API takes an
    # OHLCVSeries (a live numpy ring buffer) and returns a *single* current
    # scalar.  It is not suitable for producing a historical list[IndicatorValue]
    # over a stored range without recomputing O(n²) times.
    #
    # IndicatorService therefore requires a new vectorized/array API in
    # client/indicators.py, e.g.:
    #
    #       def compute_series(self, closes: np.ndarray,
    #                          highs: np.ndarray | None = None,
    #                          lows: np.ndarray | None = None,
    #                          volumes: np.ndarray | None = None) -> np.ndarray
    #
    # Each indicator is computed once over the loaded bar array, with cache
    # rows inserted per timestamp.  The live OHLCVSeries path remains for
    # the current, still-forming bar.

    def __init__(self, store: MarketDataStore, cache_ttl_seconds: int = 60) -> None: ...

    async def compute(
        self,
        symbol_id: int,
        period: str,
        indicator: str,          # 'SMA', 'EMA', 'RSI', 'MACD', 'ATR', ...
        params: dict,            # {"period": 20} or {"fast": 12, "slow": 26}
        from_ms: int = 0,
        to_ms: int = 0,
        use_cache: bool = True,
    ) -> list[IndicatorValue]:
        """Compute indicator values for a time range.

        Returns cached values where available; computes and caches the rest.
        """

    async def compute_latest(
        self, symbol_id: int, period: str, indicator: str, params: dict,
    ) -> IndicatorValue | None:
        """Return the most recent indicator value."""

    async def compute_multi(
        self,
        symbol_id: int,
        period: str,
        indicators: list[tuple[str, dict]],  # [("SMA", {"period": 20}), ("RSI", {"period": 14})]
        from_ms: int = 0,
        to_ms: int = 0,
    ) -> dict[str, list[IndicatorValue]]:
        """Compute multiple indicators in a single pass over the bar data."""

    async def invalidate_cache(
        self, symbol_id: int, period: str | None = None,
    ) -> int:
        """Remove cached values. Returns count deleted."""
```

### 8.2 IndicatorValue Model

```python
@dataclass(slots=True)
class IndicatorValue:
    symbol_id: int
    period: str
    indicator: str
    params: dict
    timestamp_ms: int
    value: float | None = None       # scalar (SMA, EMA, RSI, ATR)
    values: dict | None = None       # multi-value (MACD: {"line": ..., "signal": ..., "histogram": ...})
```

### 8.3 Indicator Registry

The service **does not directly use** the existing
``Indicator.compute(OHLCVSeries)`` interface.  That interface returns one
scalar value and is tied to the live ring buffer used by the strategy engine.
Instead, the service calls a new vectorized implementation per indicator:

```python
class Indicator(ABC):
    ...
    def compute_series(
        self,
        closes: np.ndarray,
        highs: np.ndarray | None = None,
        lows: np.ndarray | None = None,
        volumes: np.ndarray | None = None,
    ) -> np.ndarray:
        """Return an array of indicator values aligned with the input bars."""
```

Indicator implementations live in `client/indicators.py` (regularly tested)
and are wrapped in `market_data/indicators.py`:

```python
INDICATOR_REGISTRY: dict[str, type[Indicator]] = {
    "SMA": SMA,
    "EMA": EMA,
    "RSI": RSI,
    "ATR": ATR,
    "MOMENTUM": Momentum,
    "STOCHASTIC": Stochastic,
}
# MACD handled separately — returns arrays for line, signal and histogram
```

### 8.4 Cache Invalidation Strategy

| Event | Action |
|-------|--------|
| New bar completed | Invalidate cache entries for that bar's `timestamp_ms` and later |
| `cache_ttl_seconds` expires | Recompute on next request |
| Manual `invalidate_cache()` | Full wipe for symbol/period |
| Bar UPSERT (correction) | Invalidate from that bar's timestamp forward |

## 9. Templated Output & Formatters

### 9.1 Formatter Interface

```python
class MarketDataFormatter(ABC):
    """Pluggable output formatter for market data."""

    @abstractmethod
    def format_ticks(self, ticks: list[SpotTick]) -> str | bytes: ...
    @abstractmethod
    def format_bars(self, bars: list[Bar]) -> str | bytes: ...
    @abstractmethod
    def format_book(self, snapshot: BookSnapshot) -> str | bytes: ...
    @abstractmethod
    def format_indicators(self, values: dict[str, list[IndicatorValue]]) -> str | bytes: ...
    @abstractmethod
    def format_analysis(self, report: AnalysisReport) -> str | bytes: ...

    @property
    @abstractmethod
    def content_type(self) -> str: ...
```

### 9.2 Built-in Formatters

#### JSONFormatter (default)

```python
class JSONFormatter(MarketDataFormatter):
    content_type = "application/json"

    def format_bars(self, bars: list[Bar]) -> str:
        return json.dumps({"bars": [
            {"timestamp_ms": b.timestamp_ms, "open": b.open, "high": b.high,
             "low": b.low, "close": b.close, "volume": b.volume}
            for b in bars
        ]})
```

#### CSVFormatter

```python
class CSVFormatter(MarketDataFormatter):
    content_type = "text/csv"

    def format_bars(self, bars: list[Bar]) -> str:
        # timestamp_ms,open,high,low,close,volume
        # 1719820000000,1.08540,1.08560,1.08530,1.08550,1523
        ...

    def format_ticks(self, ticks: list[SpotTick]) -> str:
        # timestamp_ms,bid,ask,spread,mid
        ...
```

#### AnalysisReportFormatter

```python
class AnalysisReportFormatter(MarketDataFormatter):
    content_type = "application/json"

    def format_analysis(self, report: AnalysisReport) -> str:
        return json.dumps({
            "symbol": report.symbol_name,
            "period": report.period,
            "time_range": {"from": report.from_ms, "to": report.to_ms},
            "price": {
                "current": report.current_price,
                "change": report.price_change,
                "change_pct": report.price_change_pct,
                "high": report.period_high,
                "low": report.period_low,
                "range_pips": report.range_pips,
            },
            "volatility": {
                "atr": report.atr,
                "stddev": report.stddev,
                "avg_spread": report.avg_spread,
            },
            "indicators": {
                name: [{"ts": v.timestamp_ms, "value": v.value} for v in vals]
                for name, vals in report.indicators.items()
            },
            "volume": {
                "total": report.total_volume,
                "avg_per_bar": report.avg_volume,
                "vwap": report.vwap,
            },
            "order_book": {
                "spread": report.book_spread,
                "imbalance": report.book_imbalance,
                "bid_depth": report.total_bid_volume,
                "ask_depth": report.total_ask_volume,
            } if report.book_spread else None,
        })
```

### 9.3 AnalysisReport Model

```python
@dataclass
class AnalysisReport:
    symbol_id: int
    symbol_name: str
    period: str
    from_ms: int
    to_ms: int

    # Price
    current_price: float
    price_change: float
    price_change_pct: float
    period_high: float
    period_low: float
    range_pips: float

    # Volatility
    atr: float | None = None
    stddev: float | None = None
    avg_spread: float | None = None

    # Indicators (name → list of values)
    indicators: dict[str, list[IndicatorValue]] = field(default_factory=dict)

    # Volume
    total_volume: float = 0.0
    avg_volume: float = 0.0
    vwap: float | None = None

    # Order book (if available)
    book_spread: float | None = None
    book_imbalance: float | None = None
    total_bid_volume: float | None = None
    total_ask_volume: float | None = None
```

### 9.4 Formatter Selection

Formatters are selected via the `Accept` header or a `format` query parameter:

```
GET /api/market-data/bars?symbol_id=1&period=M1&format=csv
GET /api/market-data/analysis?symbol_id=1&period=H1  (Accept: application/json)
```

| `format` param | `Accept` header | Formatter |
|----------------|-----------------|-----------|
| `json` (default) | `application/json` | `JSONFormatter` |
| `csv` | `text/csv` | `CSVFormatter` |
| `analysis` | `application/json` | `AnalysisReportFormatter` |

## 10. REST API Endpoints

All new endpoints are prefixed with `/api/market-data/` and served from the
existing aiohttp server. They query the local SQLite store, not the cTrader API.

### 10.1 Snapshot Endpoints (Current State)

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/market-data/price/{symbol_id}` | Latest tick, spread, mid, change |
| GET | `/api/market-data/book/{symbol_id}` | Current order book snapshot |
| GET | `/api/market-data/bar/{symbol_id}/{period}` | Latest completed bar |

### 10.2 Historical Range Endpoints

| Method | Path | Query Params | Description |
|--------|------|-------------|-------------|
| GET | `/api/market-data/ticks/{symbol_id}` | `from`, `to`, `limit`, `format` | Tick history |
| GET | `/api/market-data/bars/{symbol_id}/{period}` | `from`, `to`, `limit`, `format` | Bar history |
| GET | `/api/market-data/depth/{symbol_id}` | `from`, `to`, `limit` | Depth event history |

### 10.3 Analysis Endpoints

| Method | Path | Query Params | Description |
|--------|------|-------------|-------------|
| GET | `/api/market-data/analysis/{symbol_id}` | `period`, `from`, `to` | Full analysis report |
| GET | `/api/market-data/indicators/{symbol_id}` | `period`, `indicators`, `from`, `to` | Indicator values |
| GET | `/api/market-data/statistics/{symbol_id}` | `from`, `to` | Tick statistics (VWAP, spread, rate) |

### 10.4 Streaming Endpoints

| Method | Path | Query Params | Description |
|--------|------|-------------|-------------|
| GET | `/api/market-data/stream` | `symbol_id`, `types`, `from`, `tail` | SSE stream |
| WS | `/ws/market-data` | (message-based) | Replay + live tail |

### 10.5 Metadata Endpoints

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/market-data/symbols` | All symbols with stored data |
| GET | `/api/market-data/coverage/{symbol_id}` | Data coverage (ranges, counts) |
| POST | `/api/market-data/prune` | Trigger retention pruning |

### 10.6 Example Requests

```bash
# Current price for EURUSD (symbol_id=1)
curl http://localhost:3300/api/market-data/price/1

# Last 100 M1 bars as CSV
curl "http://localhost:3300/api/market-data/bars/1/M1?limit=100&format=csv"

# Full analysis report with indicators
curl "http://localhost:3300/api/market-data/analysis/1?period=H1&from=1719700000000"

# SSE stream of ticks + depth, tail live after replay
curl "http://localhost:3300/api/market-data/stream?symbol_id=1&types=tick,depth&from=1719820000000&tail=true"

# Compute SMA(20) and RSI(14) on H1 bars
curl "http://localhost:3300/api/market-data/indicators/1?period=H1&indicators=SMA:20,RSI:14"
```

## 11. File Structure

New files live under a `market_data/` package alongside the existing `storage/` package.
The existing `storage/` modules remain unchanged for backward compatibility.

```
ctrader_openapi/
├── storage/                          # EXISTING
│   ├── __init__.py
│   ├── tick_store.py                 # TickStore ABC
│   ├── noop_store.py                 # NoOpTickStore (safe default)
│   ├── sqlite_store.py              # SQLiteTickStore (deprecated)
│   └── aggregator.py                # aggregate_ticks_to_bars (canonical)
│
├── market_data/                      # Market data layer
│   ├── __init__.py                   # Public API re-exports
│   ├── store.py                      # MarketDataStore (batched SQLite writer)
│   ├── models.py                     # Response dataclasses
│   ├── book_builder.py              # OrderBookBuilder (live book from deltas)
│   ├── query.py                      # DataQueryService (snapshot + range queries)
│   ├── stream.py                     # MarketDataStream (replay + live tail)
│   ├── indicators.py                # IndicatorService (cached computation)
│   ├── formatters.py                # JSON + CSV formatters
│   ├── retention.py                 # RetentionManager (background pruning)
│   └── routes.py                    # aiohttp route handlers for /api/market-data/*
```

## 12. Implementation Plan

### Phase 1: Core Storage (Foundation)

| # | Task | Files | Depends On |
|---|------|-------|-----------|
| 1.1 | `market_data/models.py` — all response dataclasses | `market_data/models.py` | — |
| 1.2 | `market_data/store.py` — `MarketDataStore` with schema init, batched writes, read methods | `market_data/store.py` | 1.1 |
| 1.3 | `market_data/book_builder.py` — `OrderBookBuilder` | `market_data/book_builder.py` | 1.1 |
| 1.4 | `market_data/retention.py` — `RetentionManager` with background pruning | `market_data/retention.py` | 1.2 |
| 1.5 | Tests for store, book builder, retention | `tests/test_market_data_store.py`, `tests/test_book_builder.py` | 1.2, 1.3 |

### Phase 2: Query & Streaming

| # | Task | Files | Depends On |
|---|------|-------|-----------|
| 2.1 | `market_data/query.py` — `DataQueryService` | `market_data/query.py` | 1.2, 1.3 |
| 2.2 | `market_data/stream.py` — `MarketDataStream` (replay + tail) | `market_data/stream.py` | 1.2 |
| 2.3 | Tests for query service and streaming | `tests/test_query.py`, `tests/test_stream.py` | 2.1, 2.2 |

### Phase 3: Indicators & Formatters

| # | Task | Files | Depends On |
|---|------|-------|-----------|
| 3.1 | `market_data/indicators.py` — `IndicatorService` with caching | `market_data/indicators.py` | 1.2 |
| 3.2 | `market_data/formatters.py` — JSON, CSV, Analysis formatters | `market_data/formatters.py` | 1.1 |
| 3.3 | Tests for indicators and formatters | `tests/test_indicators_service.py`, `tests/test_formatters.py` | 3.1, 3.2 |

### Phase 4: API Integration

| # | Task | Files | Depends On |
|---|------|-------|-----------|
| 4.1 | `market_data/routes.py` — aiohttp handlers | `market_data/routes.py` | 2.1, 3.1, 3.2 |
| 4.2 | Register routes in `server/app.py` | `server/app.py` | 4.1 |
| 4.3 | Wire `MarketDataStore` into `MarketDataManager` in connection setup | `server/app.py` | 1.2 |
| 4.4 | Integration tests | `tests/test_market_data_api.py` | 4.1, 4.2 |

### Phase 5: Polish

| # | Task | Files | Depends On |
|---|------|-------|-----------|
| 5.1 | `market_data/__init__.py` — public API re-exports | `market_data/__init__.py` | all |
| 5.2 | Update `pyproject.toml` — add `market_data` to package data | `pyproject.toml` | — |
| 5.3 | Documentation update in README | `README.md` | all |

### Dependency Graph

```
Phase 1                Phase 2              Phase 3              Phase 4
┌──────────┐          ┌──────────┐         ┌──────────┐         ┌──────────┐
│ models   │─────────▶│ query    │         │ indicators│────────▶│ routes   │
│ store    │──┐       │ stream   │────────▶│ formatters│──┐      │ app.py   │
│ book_bld │  │       └──────────┘         └──────────┘  │      └──────────┘
│ retention│  │                                           │
└──────────┘  │       Phase 5                             │
              │       ┌──────────┐                        │
              └──────▶│ __init__ │◀───────────────────────┘
                      │ pyproject│
                      │ README   │
                      └──────────┘
```

---

## 13. Key Design Decisions

| Decision | Alternative Considered | Why This Won |
|----------|----------------------|-------------|
| **SQLite over PostgreSQL** | PostgreSQL, DuckDB | Zero-config, single-file, already used for tokens, WAL handles concurrent reads |
| **Batched writes over per-row** | Per-row (current) | ~100× throughput improvement at tick frequency |
| **Single shared connection + locking** | Connection-per-call or separate reader pool | Current SQLiteTickStore uses one connection; serializing all access with a lock is the minimal correct fix. Future optimization can use separate reader connections for lock-free reads. |
| **One transaction per flush** | One commit per table | Commits are the expensive fsync; group all buffers into a single transaction. |
| **JSON columns for book snapshots** | Normalized rows per level | Flexible level count; plus denormalized top-of-book columns so spread history stays queryable without JSON parsing. |
| **Append-only depth_events + snapshots** | Only snapshots | Full audit trail, replay capability, book reconstruction |
| **Indicator cache in SQLite** | In-memory dict | Survives restarts, shared across processes, bounded by TTL |
| **Canonical params hash** | Raw `params_json` in UNIQUE | Prevents duplicate cache rows caused by whitespace/key-order differences in JSON. |
| **Vectorized indicator API** | Reuse `compute(OHLCVSeries)` | The existing live-only scalar API cannot produce historical series efficiently. |
| **Formatter ABC over hardcoded JSON** | Hardcoded JSON | CSV for spreadsheets, analysis reports for dashboards |
| **SSE alongside WebSocket** | WebSocket only | Simpler for HTTP-only clients, curl-friendly, no upgrade needed |
| **New `market_data/` package** | Extend `storage/` | Clean separation of concerns; `storage/` stays as low-level interface |
| **`MarketDataStore` implements `TickStore`** | New interface | Backwards compatible, but the integration still needs care: `MarketDataManager._persist` creates a task per event and should hand batches to the store's buffer directly instead. |
| **DuckDB for analytics** | Pure SQLite aggregates | Analytical queries (VWAP, histograms, tick stats, indicator backfills) are orders of magnitude faster in DuckDB for large ranges. |

---

## 14. Performance Targets

> These values are **design goals** — not measured benchmarks. A benchmark
> harness (`scripts/bench_store.py`) is required to validate any claim before
> it is used in sizing or marketing documentation.

| Metric | Target | Method |
|--------|--------|--------|
| Tick ingestion | 10,000 ticks/sec | Batched writes, WAL mode, single transaction per flush |
| Bar query (10k bars) | < 50ms | Index-only range scan |
| Tick query (10k ticks) | < 50ms | Covering index or sequence scan over a narrow time range |
| Book snapshot write | < 5ms | Single INSERT |
| Indicator compute (SMA 200, 1k bars) | < 10ms (cached) | Cache hit; uncached backfills use the vectorized array path |
| SSE stream latency | < 100ms | Buffered flush interval, plus gap-free handoff overhead |
| Concurrent readers | 10+ | WAL mode with **separate reader connections** (future optimization) |
