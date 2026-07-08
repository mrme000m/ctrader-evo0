"""Batched, locked SQLite market data store implementing :class:`TickStore`."""

from __future__ import annotations

import asyncio
import contextlib
import json
import sqlite3
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.storage.tick_store import TickStore

from .models import BookSnapshot

_SCHEMA_SQL = """
PRAGMA journal_mode   = WAL;
PRAGMA synchronous    = NORMAL;
PRAGMA cache_size     = -64000;
PRAGMA temp_store     = MEMORY;
PRAGMA mmap_size      = 268435456;
PRAGMA busy_timeout   = 5000;

PRAGMA user_version = 1;

CREATE TABLE IF NOT EXISTS ticks (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    account_id    INTEGER NOT NULL DEFAULT 0,
    timestamp_ms  INTEGER NOT NULL,
    bid           REAL    NOT NULL,
    ask           REAL    NOT NULL,
    symbol_name   TEXT
);

CREATE INDEX IF NOT EXISTS idx_ticks_sym_ts
    ON ticks(symbol_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_ticks_acct
    ON ticks(account_id, symbol_id, timestamp_ms);

CREATE TABLE IF NOT EXISTS bars (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    account_id    INTEGER NOT NULL DEFAULT 0,
    period        TEXT    NOT NULL,
    timestamp_ms  INTEGER NOT NULL,
    open          REAL    NOT NULL,
    high          REAL    NOT NULL,
    low           REAL    NOT NULL,
    close         REAL    NOT NULL,
    volume        REAL    NOT NULL DEFAULT 0,
    symbol_name   TEXT,
    CONSTRAINT uq_bar UNIQUE (symbol_id, period, timestamp_ms)
);

CREATE INDEX IF NOT EXISTS idx_bars_sym_per_ts
    ON bars(symbol_id, period, timestamp_ms);

CREATE TABLE IF NOT EXISTS depth_events (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    account_id    INTEGER NOT NULL DEFAULT 0,
    quote_id      INTEGER NOT NULL,
    side          TEXT    NOT NULL,
    price         REAL    NOT NULL,
    size          REAL    NOT NULL DEFAULT 0,
    timestamp_ms  INTEGER NOT NULL,
    event_type    TEXT    NOT NULL DEFAULT 'UPSERT'
);

CREATE INDEX IF NOT EXISTS idx_depth_sym_ts
    ON depth_events(symbol_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_depth_sym_ts_qid
    ON depth_events(symbol_id, timestamp_ms, quote_id);

CREATE TABLE IF NOT EXISTS book_snapshots (
    id              INTEGER PRIMARY KEY,
    symbol_id       INTEGER NOT NULL,
    account_id      INTEGER NOT NULL DEFAULT 0,
    timestamp_ms    INTEGER NOT NULL,
    bids_json       TEXT    NOT NULL,
    asks_json       TEXT    NOT NULL,
    best_bid        REAL,
    best_ask        REAL,
    spread          REAL,
    total_bid_volume REAL,
    total_ask_volume REAL,
    depth_levels    INTEGER DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_book_snap_sym_ts
    ON book_snapshots(symbol_id, timestamp_ms);
CREATE INDEX IF NOT EXISTS idx_book_snap_spread
    ON book_snapshots(symbol_id, timestamp_ms, spread);

CREATE TABLE IF NOT EXISTS indicator_cache (
    id            INTEGER PRIMARY KEY,
    symbol_id     INTEGER NOT NULL,
    period        TEXT    NOT NULL,
    indicator     TEXT    NOT NULL,
    params_json   TEXT    NOT NULL DEFAULT '{}',
    params_hash   TEXT    NOT NULL,
    timestamp_ms  INTEGER NOT NULL,
    value         REAL,
    value_json    TEXT,
    computed_at   REAL    NOT NULL,
    CONSTRAINT uq_indicator UNIQUE (symbol_id, period, indicator, params_hash, timestamp_ms)
);

CREATE INDEX IF NOT EXISTS idx_ind_cache_lookup
    ON indicator_cache(symbol_id, period, indicator, params_hash, timestamp_ms);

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

CREATE TABLE IF NOT EXISTS retention_log (
    id            INTEGER PRIMARY KEY,
    table_name    TEXT    NOT NULL,
    deleted_before_ms INTEGER NOT NULL,
    rows_deleted  INTEGER NOT NULL,
    executed_at   REAL    NOT NULL
);
"""

_INSERT_TICK_SQL = """
INSERT INTO ticks (symbol_id, account_id, timestamp_ms, bid, ask, symbol_name)
VALUES (?, ?, ?, ?, ?, ?)
"""

_INSERT_BAR_SQL = """
INSERT INTO bars (symbol_id, account_id, period, timestamp_ms,
                  open, high, low, close, volume, symbol_name)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(symbol_id, period, timestamp_ms) DO UPDATE SET
    open=excluded.open,
    high=excluded.high,
    low=excluded.low,
    close=excluded.close,
    volume=excluded.volume,
    symbol_name=excluded.symbol_name
"""

_INSERT_DEPTH_SQL = """
INSERT INTO depth_events (symbol_id, account_id, quote_id, side,
                          price, size, timestamp_ms, event_type)
VALUES (?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_SNAPSHOT_SQL = """
INSERT INTO book_snapshots (
    symbol_id, account_id, timestamp_ms, bids_json, asks_json,
    best_bid, best_ask, spread, total_bid_volume, total_ask_volume, depth_levels
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""


@dataclass
class _WriteBuffer:
    """Internal batch buffer for a single table."""

    table: str
    rows: list[tuple]
    sql: str
    max_size: int
    cap_size: int
    last_flush_ms: int = 0

    @property
    def is_ready(self) -> bool:
        return len(self.rows) >= self.max_size

    @property
    def is_full(self) -> bool:
        return len(self.rows) >= self.cap_size

    def drain(self) -> list[tuple]:
        rows, self.rows = self.rows, []
        self.last_flush_ms = int(time.time() * 1000)
        return rows


class MarketDataStore(TickStore):
    """High-performance SQLite market data store with batched writes.

    A single shared ``sqlite3.Connection`` is cached for the lifetime of the
    store. Because ``asyncio.to_thread()`` dispatches onto a
    ``ThreadPoolExecutor`` with multiple worker threads, every database access
    is serialized with ``self._db_lock``. Buffers are flushed in a single
    transaction.

    Parameters
    ----------
    path:
        SQLite database file path. ``":memory:"`` for tests.
    flush_interval_ms:
        Maximum time between flushes (default 500ms).
    flush_batch_size:
        Row count that triggers an immediate flush (default 500).
    cap_size:
        Per-table in-memory buffer hard cap. Hit => force flush so the
        buffer never grows unbounded (default 100_000).
    """

    def __init__(
        self,
        path: str | Path = "market_data.db",
        flush_interval_ms: int = 500,
        flush_batch_size: int = 500,
        cap_size: int = 100_000,
    ) -> None:
        self._path = str(path)
        self._conn: sqlite3.Connection | None = None

        self._flush_interval_ms = flush_interval_ms
        self._flush_batch_size = flush_batch_size
        self._cap_size = cap_size

        self._db_lock = threading.Lock()
        self._schema_ready = False
        self._closed = False

        self._buffer_ticks = _WriteBuffer(
            "ticks", [], _INSERT_TICK_SQL, flush_batch_size, cap_size
        )
        self._buffer_bars = _WriteBuffer(
            "bars", [], _INSERT_BAR_SQL, flush_batch_size, cap_size
        )
        self._buffer_depth = _WriteBuffer(
            "depth_events", [], _INSERT_DEPTH_SQL, flush_batch_size, cap_size
        )
        self._buffer_snapshots = _WriteBuffer(
            "book_snapshots", [], _INSERT_SNAPSHOT_SQL, 10, 1_000
        )

        self._flush_task: asyncio.Task[None] | None = None

    # ------------------------------------------------------------------
    # Connection & schema
    # ------------------------------------------------------------------

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = self._create_connection()
        return self._conn

    def _init_schema_sync(self, conn: sqlite3.Connection) -> None:
        with self._db_lock:
            conn.executescript(_SCHEMA_SQL)
            conn.commit()

    async def _ensure_schema(self) -> None:
        if not self._schema_ready:
            await asyncio.to_thread(self._init_schema_sync, self._get_conn())
            self._schema_ready = True
            self._start_flush_task()

    def _start_flush_task(self) -> None:
        if self._flush_task is None:
            self._flush_task = asyncio.create_task(self._flush_loop())

    async def _flush_loop(self) -> None:
        try:
            while not self._closed:
                await asyncio.sleep(self._flush_interval_ms / 1000)
                if not self._closed:
                    await self.flush()
        except asyncio.CancelledError:
            pass

    # ------------------------------------------------------------------
    # Batch flush
    # ------------------------------------------------------------------

    async def flush(self) -> int:
        """Force-flush all pending buffers in one transaction.

        Returns the total rows written.
        """
        payloads: list[tuple[str, list[tuple]]] = []
        total = 0
        for buf in (
            self._buffer_ticks,
            self._buffer_bars,
            self._buffer_depth,
            self._buffer_snapshots,
        ):
            rows = buf.drain()
            if rows:
                payloads.append((buf.sql, rows))
                total += len(rows)

        if not payloads:
            return 0

        def _write(conn: sqlite3.Connection, items: Any) -> None:
            with self._db_lock:
                for sql, rows in items:
                    conn.executemany(sql, rows)
                conn.commit()

        await asyncio.to_thread(_write, self._get_conn(), payloads)
        await self._update_symbol_registry()
        return total

    # ------------------------------------------------------------------
    # Write path
    # ------------------------------------------------------------------

    async def store_tick(self, tick: SpotTick) -> None:
        await self._ensure_schema()
        self._buffer_ticks.rows.append(
            (
                tick.symbol_id,
                tick.account_id,
                tick.timestamp_ms,
                tick.bid,
                tick.ask,
                tick.symbol_name,
            )
        )
        if self._buffer_ticks.is_ready or self._buffer_ticks.is_full:
            await self.flush()

    async def store_ticks(self, ticks: Sequence[SpotTick]) -> None:
        if not ticks:
            return
        await self._ensure_schema()
        self._buffer_ticks.rows.extend(
            (
                t.symbol_id,
                t.account_id,
                t.timestamp_ms,
                t.bid,
                t.ask,
                t.symbol_name,
            )
            for t in ticks
        )
        if self._buffer_ticks.is_ready or self._buffer_ticks.is_full:
            await self.flush()

    async def store_bar(self, bar: Bar) -> None:
        await self._ensure_schema()
        self._buffer_bars.rows.append(
            (
                bar.symbol_id,
                bar.account_id,
                bar.period,
                bar.timestamp_ms,
                bar.open,
                bar.high,
                bar.low,
                bar.close,
                bar.volume,
                bar.symbol_name,
            )
        )
        if self._buffer_bars.is_ready or self._buffer_bars.is_full:
            await self.flush()

    async def store_bars(self, bars: Sequence[Bar]) -> None:
        if not bars:
            return
        await self._ensure_schema()
        self._buffer_bars.rows.extend(
            (
                b.symbol_id,
                b.account_id,
                b.period,
                b.timestamp_ms,
                b.open,
                b.high,
                b.low,
                b.close,
                b.volume,
                b.symbol_name,
            )
            for b in bars
        )
        if self._buffer_bars.is_ready or self._buffer_bars.is_full:
            await self.flush()

    async def store_depth_quote(self, quote: DepthQuote) -> None:
        await self._ensure_schema()
        ts = quote.timestamp_ms if quote.timestamp_ms else int(time.time() * 1000)
        event_type = "DELETE" if quote.size == 0 else "UPSERT"
        self._buffer_depth.rows.append(
            (
                quote.symbol_id,
                quote.account_id,
                quote.quote_id,
                quote.type,
                quote.price,
                quote.size,
                ts,
                event_type,
            )
        )
        if self._buffer_depth.is_ready or self._buffer_depth.is_full:
            await self.flush()

    async def store_depth_quotes(self, quotes: Sequence[DepthQuote]) -> None:
        if not quotes:
            return
        await self._ensure_schema()
        self._buffer_depth.rows.extend(
            (
                q.symbol_id,
                q.account_id,
                q.quote_id,
                q.type,
                q.price,
                q.size,
                q.timestamp_ms if q.timestamp_ms else int(time.time() * 1000),
                "DELETE" if q.size == 0 else "UPSERT",
            )
            for q in quotes
        )
        if self._buffer_depth.is_ready or self._buffer_depth.is_full:
            await self.flush()

    async def store_book_snapshot(
        self,
        symbol_id: int,
        bids: list[tuple[float, float]],
        asks: list[tuple[float, float]],
        timestamp_ms: int,
        account_id: int = 0,
    ) -> None:
        """Store a point-in-time order book snapshot."""
        await self._ensure_schema()
        bids_json = json.dumps(bids)
        asks_json = json.dumps(asks)
        best_bid = bids[0][0] if bids else None
        best_ask = asks[0][0] if asks else None
        spread = (
            (best_ask - best_bid)
            if (best_bid is not None and best_ask is not None)
            else None
        )
        total_bid = sum(size for _, size in bids)
        total_ask = sum(size for _, size in asks)
        self._buffer_snapshots.rows.append(
            (
                symbol_id,
                account_id,
                timestamp_ms,
                bids_json,
                asks_json,
                best_bid,
                best_ask,
                spread,
                total_bid,
                total_ask,
                len(bids),
            )
        )
        if self._buffer_snapshots.is_ready or self._buffer_snapshots.is_full:
            await self.flush()

    # ------------------------------------------------------------------
    # Read path
    # ------------------------------------------------------------------

    async def get_ticks(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10_000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[SpotTick]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[SpotTick]:
            sql = """
                SELECT symbol_id, account_id, timestamp_ms, bid, ask, symbol_name
                FROM ticks
                WHERE symbol_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
            """
            params: list[Any] = [symbol_id, from_timestamp_ms, to_timestamp_ms]
            if account_id is not None:
                sql += " AND account_id = ?"
                params.append(account_id)
            sql += " ORDER BY timestamp_ms, id LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            with self._db_lock:
                rows = conn.execute(sql, params).fetchall()
            return [
                SpotTick(
                    symbol_id=row["symbol_id"],
                    symbol_name=row["symbol_name"] or str(row["symbol_id"]),
                    bid=row["bid"],
                    ask=row["ask"],
                    timestamp_ms=row["timestamp_ms"],
                    account_id=row["account_id"],
                )
                for row in rows
            ]

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_bars(
        self,
        symbol_id: int,
        period: str,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10_000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[Bar]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[Bar]:
            sql = """
                SELECT symbol_id, account_id, period, timestamp_ms,
                       open, high, low, close, volume, symbol_name
                FROM bars
                WHERE symbol_id = ? AND period = ?
                      AND timestamp_ms >= ? AND timestamp_ms <= ?
            """
            params: list[Any] = [symbol_id, period, from_timestamp_ms, to_timestamp_ms]
            if account_id is not None:
                sql += " AND account_id = ?"
                params.append(account_id)
            sql += " ORDER BY timestamp_ms, id LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            with self._db_lock:
                rows = conn.execute(sql, params).fetchall()
            return [
                Bar(
                    symbol_id=row["symbol_id"],
                    symbol_name=row["symbol_name"] or str(row["symbol_id"]),
                    period=row["period"],
                    open=row["open"],
                    high=row["high"],
                    low=row["low"],
                    close=row["close"],
                    volume=row["volume"],
                    timestamp_ms=row["timestamp_ms"],
                    account_id=row["account_id"],
                )
                for row in rows
            ]

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_depth_quotes(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10_000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[DepthQuote]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[DepthQuote]:
            sql = """
                SELECT symbol_id, account_id, quote_id, side, price, size, timestamp_ms
                FROM depth_events
                WHERE symbol_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
            """
            params: list[Any] = [symbol_id, from_timestamp_ms, to_timestamp_ms]
            if account_id is not None:
                sql += " AND account_id = ?"
                params.append(account_id)
            sql += " ORDER BY timestamp_ms, id LIMIT ? OFFSET ?"
            params.extend([limit, offset])
            with self._db_lock:
                rows = conn.execute(sql, params).fetchall()
            return [
                DepthQuote(
                    quote_id=row["quote_id"],
                    symbol_id=row["symbol_id"],
                    type=row["side"],
                    price=row["price"],
                    size=row["size"],
                    account_id=row["account_id"],
                    timestamp_ms=row["timestamp_ms"],
                )
                for row in rows
            ]

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_latest_tick(self, symbol_id: int) -> SpotTick | None:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> SpotTick | None:
            with self._db_lock:
                row = conn.execute(
                    """
                    SELECT symbol_id, account_id, timestamp_ms, bid, ask, symbol_name
                    FROM ticks
                    WHERE symbol_id = ?
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                    (symbol_id,),
                ).fetchone()
            if row is None:
                return None
            return SpotTick(
                symbol_id=row["symbol_id"],
                symbol_name=row["symbol_name"] or str(row["symbol_id"]),
                bid=row["bid"],
                ask=row["ask"],
                timestamp_ms=row["timestamp_ms"],
                account_id=row["account_id"],
            )

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_latest_bar(self, symbol_id: int, period: str) -> Bar | None:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> Bar | None:
            with self._db_lock:
                row = conn.execute(
                    """
                    SELECT symbol_id, account_id, period, timestamp_ms,
                           open, high, low, close, volume, symbol_name
                    FROM bars
                    WHERE symbol_id = ? AND period = ?
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                    (symbol_id, period),
                ).fetchone()
            if row is None:
                return None
            return Bar(
                symbol_id=row["symbol_id"],
                symbol_name=row["symbol_name"] or str(row["symbol_id"]),
                period=row["period"],
                open=row["open"],
                high=row["high"],
                low=row["low"],
                close=row["close"],
                volume=row["volume"],
                timestamp_ms=row["timestamp_ms"],
                account_id=row["account_id"],
            )

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_latest_book_snapshot(self, symbol_id: int) -> BookSnapshot | None:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> BookSnapshot | None:
            with self._db_lock:
                row = conn.execute(
                    """
                    SELECT symbol_id, timestamp_ms,
                           bids_json, asks_json, best_bid, best_ask,
                           spread, total_bid_volume, total_ask_volume, depth_levels
                    FROM book_snapshots
                    WHERE symbol_id = ?
                    ORDER BY timestamp_ms DESC, id DESC
                    LIMIT 1
                    """,
                    (symbol_id,),
                ).fetchone()
            if row is None:
                return None
            return BookSnapshot(
                symbol_id=row["symbol_id"],
                timestamp_ms=row["timestamp_ms"],
                bids=json.loads(row["bids_json"]),
                asks=json.loads(row["asks_json"]),
                spread=row["spread"] or 0.0,
                mid=((row["best_bid"] or 0.0) + (row["best_ask"] or 0.0)) / 2,
                depth_levels=row["depth_levels"] or 0,
                total_bid_volume=row["total_bid_volume"] or 0.0,
                total_ask_volume=row["total_ask_volume"] or 0.0,
            )

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_available_symbols(self) -> list[dict[str, Any]]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            with self._db_lock:
                rows = conn.execute(
                    """
                    SELECT symbol_id, symbol_name, digits, lot_size,
                           min_volume, step_volume, category, asset_class,
                           enabled, first_tick_ms, last_tick_ms,
                           first_bar_ms, last_bar_ms, tick_count, bar_count, updated_at
                    FROM symbol_registry
                    ORDER BY symbol_name
                    """
                ).fetchall()
            return [dict(r) for r in rows]

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_data_coverage(self, symbol_id: int) -> dict[str, Any]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> dict[str, Any]:
            with self._db_lock:
                tick_row = conn.execute(
                    "SELECT MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*) FROM ticks WHERE symbol_id = ?",
                    (symbol_id,),
                ).fetchone()
                bar_rows = conn.execute(
                    "SELECT period, MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*) FROM bars WHERE symbol_id = ? GROUP BY period",
                    (symbol_id,),
                ).fetchall()
                depth_row = conn.execute(
                    "SELECT MIN(timestamp_ms), MAX(timestamp_ms), COUNT(*) FROM depth_events WHERE symbol_id = ?",
                    (symbol_id,),
                ).fetchone()
                snap_row = conn.execute(
                    "SELECT COUNT(*) FROM book_snapshots WHERE symbol_id = ?",
                    (symbol_id,),
                ).fetchone()
            bar_ranges = {}
            bar_counts = {}
            for r in bar_rows:
                bar_ranges[r["period"]] = (r["MIN(timestamp_ms)"], r["MAX(timestamp_ms)"])
                bar_counts[r["period"]] = r["COUNT(*)"]
            return {
                "symbol_id": symbol_id,
                "tick_range": (tick_row["MIN(timestamp_ms)"], tick_row["MAX(timestamp_ms)"])
                if tick_row["MIN(timestamp_ms)"] is not None
                else None,
                "tick_count": tick_row["COUNT(*)"] or 0,
                "bar_ranges": bar_ranges,
                "bar_counts": bar_counts,
                "depth_range": (depth_row["MIN(timestamp_ms)"], depth_row["MAX(timestamp_ms)"])
                if depth_row["MIN(timestamp_ms)"] is not None
                else None,
                "depth_count": depth_row["COUNT(*)"] or 0,
                "snapshot_count": snap_row["COUNT(*)"] or 0,
            }

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def _update_symbol_registry(self) -> None:
        """Update symbol_registry counters after a flush."""

        def _upsert(conn: sqlite3.Connection) -> None:
            now = time.time()
            with self._db_lock:
                # Update tick stats
                conn.execute(
                    """
                    INSERT INTO symbol_registry (symbol_id, symbol_name, updated_at, tick_count, first_tick_ms, last_tick_ms)
                    SELECT symbol_id, COALESCE(MAX(symbol_name), CAST(symbol_id AS TEXT)), ?, COUNT(*), MIN(timestamp_ms), MAX(timestamp_ms)
                    FROM ticks
                    GROUP BY symbol_id
                    ON CONFLICT(symbol_id) DO UPDATE SET
                        tick_count=excluded.tick_count,
                        first_tick_ms=COALESCE(excluded.first_tick_ms, symbol_registry.first_tick_ms),
                        last_tick_ms=excluded.last_tick_ms,
                        updated_at=excluded.updated_at,
                        symbol_name=COALESCE(excluded.symbol_name, symbol_registry.symbol_name)
                    """,
                    (now,),
                )
                # Update bar stats
                conn.execute(
                    """
                    INSERT INTO symbol_registry (symbol_id, symbol_name, updated_at, bar_count, first_bar_ms, last_bar_ms)
                    SELECT symbol_id, COALESCE(MAX(symbol_name), CAST(symbol_id AS TEXT)), ?, COUNT(*), MIN(timestamp_ms), MAX(timestamp_ms)
                    FROM bars
                    GROUP BY symbol_id
                    ON CONFLICT(symbol_id) DO UPDATE SET
                        bar_count=excluded.bar_count,
                        first_bar_ms=COALESCE(excluded.first_bar_ms, symbol_registry.first_bar_ms),
                        last_bar_ms=excluded.last_bar_ms,
                        updated_at=excluded.updated_at,
                        symbol_name=COALESCE(excluded.symbol_name, symbol_registry.symbol_name)
                    """,
                    (now,),
                )
                conn.commit()

        await asyncio.to_thread(_upsert, self._get_conn())

    # ------------------------------------------------------------------
    # Retention
    # ------------------------------------------------------------------

    async def prune(self, table: str, older_than_ms: int, max_delete: int = 50_000) -> int:
        """Delete rows older than *older_than_ms* (chunked)."""
        if table not in (
            "ticks",
            "bars",
            "depth_events",
            "book_snapshots",
            "indicator_cache",
        ):
            raise ValueError(f"Unsupported table: {table}")
        await self._ensure_schema()

        def _delete(conn: sqlite3.Connection) -> int:
            with self._db_lock:
                if max_delete > 0:
                    cur = conn.execute(
                        f"""
                        DELETE FROM {table}
                        WHERE rowid IN (
                            SELECT rowid FROM {table}
                            WHERE timestamp_ms < ?
                            ORDER BY timestamp_ms
                            LIMIT ?
                        )
                        """,
                        (older_than_ms, max_delete),
                    )
                else:
                    cur = conn.execute(
                        f"DELETE FROM {table} WHERE timestamp_ms < ?",
                        (older_than_ms,),
                    )
                deleted = cur.rowcount
                if deleted:
                    conn.execute(
                        """
                        INSERT INTO retention_log (table_name, deleted_before_ms, rows_deleted, executed_at)
                        VALUES (?, ?, ?, ?)
                        """,
                        (table, older_than_ms, deleted, time.time()),
                    )
                conn.commit()
                return deleted

        return await asyncio.to_thread(_delete, self._get_conn())

    # ------------------------------------------------------------------
    # Indicator cache (encapsulated for IndicatorService)
    # ------------------------------------------------------------------

    async def get_indicator_cache(
        self,
        symbol_id: int,
        period: str,
        indicator: str,
        params_hash: str,
        from_ms: int,
        to_ms: int,
        min_computed_at: float,
    ) -> list[dict[str, Any]]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[dict[str, Any]]:
            with self._db_lock:
                rows = conn.execute(
                    """
                    SELECT timestamp_ms, value, value_json
                    FROM indicator_cache
                    WHERE symbol_id = ? AND period = ? AND indicator = ?
                      AND params_hash = ? AND computed_at >= ?
                      AND timestamp_ms BETWEEN ? AND ?
                    ORDER BY timestamp_ms
                    """,
                    (symbol_id, period, indicator, params_hash,
                     min_computed_at, from_ms, to_ms),
                ).fetchall()
            return [dict(r) for r in rows]

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def put_indicator_cache(
        self,
        symbol_id: int,
        period: str,
        indicator: str,
        params_json: str,
        params_hash: str,
        rows: list[tuple],
    ) -> None:
        await self._ensure_schema()

        def _insert(conn: sqlite3.Connection) -> None:
            with self._db_lock:
                conn.executemany(
                    """
                    INSERT INTO indicator_cache
                        (symbol_id, period, indicator, params_json, params_hash,
                         timestamp_ms, value, value_json, computed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol_id, period, indicator, params_hash, timestamp_ms)
                    DO UPDATE SET
                        value=excluded.value,
                        value_json=excluded.value_json,
                        computed_at=excluded.computed_at
                    """,
                    rows,
                )
                conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def delete_indicator_cache(
        self, symbol_id: int, period: str | None = None
    ) -> int:
        await self._ensure_schema()
        sql = "DELETE FROM indicator_cache WHERE symbol_id = ?"
        params: list[Any] = [symbol_id]
        if period is not None:
            sql += " AND period = ?"
            params.append(period)

        def _delete(conn: sqlite3.Connection) -> int:
            with self._db_lock:
                cur = conn.execute(sql, params)
                conn.commit()
                return cur.rowcount

        return await asyncio.to_thread(_delete, self._get_conn())

    # ------------------------------------------------------------------
    # SQL aggregate queries (avoid loading raw rows into Python)
    # ------------------------------------------------------------------

    async def get_tick_statistics(
        self, symbol_id: int, from_ms: int, to_ms: int
    ) -> dict[str, Any] | None:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> dict[str, Any] | None:
            with self._db_lock:
                row = conn.execute(
                    """
                    SELECT
                        COUNT(*)                     AS tick_count,
                        MIN(bid)                     AS bid_min,
                        MAX(bid)                     AS bid_max,
                        AVG(bid)                     AS bid_mean,
                        MIN(ask)                     AS ask_min,
                        MAX(ask)                     AS ask_max,
                        AVG(ask)                     AS ask_mean,
                        MIN(ask - bid)               AS spread_min,
                        MAX(ask - bid)               AS spread_max,
                        AVG(ask - bid)               AS spread_mean,
                        AVG((bid + ask) / 2.0)       AS vwap
                    FROM ticks
                    WHERE symbol_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
                    """,
                    (symbol_id, from_ms, to_ms),
                ).fetchone()
            if row is None or row["tick_count"] == 0:
                return None
            return dict(row)

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_vwap(self, symbol_id: int, from_ms: int, to_ms: int) -> float | None:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> float | None:
            with self._db_lock:
                row = conn.execute(
                    """
                    SELECT AVG((bid + ask) / 2.0) AS vwap
                    FROM ticks
                    WHERE symbol_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
                    """,
                    (symbol_id, from_ms, to_ms),
                ).fetchone()
            if row is None or row["vwap"] is None:
                return None
            return float(row["vwap"])

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_symbol_name(self, symbol_id: int) -> str | None:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> str | None:
            with self._db_lock:
                row = conn.execute(
                    "SELECT symbol_name FROM symbol_registry WHERE symbol_id = ?",
                    (symbol_id,),
                ).fetchone()
            return row["symbol_name"] if row else None

        return await asyncio.to_thread(_fetch, self._get_conn())

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    async def close(self) -> None:
        self._closed = True
        if self._flush_task is not None:
            self._flush_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._flush_task
        if self._conn is not None:

            def _shutdown(conn: sqlite3.Connection) -> None:
                with self._db_lock:
                    conn.close()

            await asyncio.to_thread(_shutdown, self._conn)
            self._conn = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": self.__class__.__name__,
            "path": self._path,
            "flush_interval_ms": self._flush_interval_ms,
            "flush_batch_size": self._flush_batch_size,
            "buffered_rows": sum(
                len(buf.rows)
                for buf in (
                    self._buffer_ticks,
                    self._buffer_bars,
                    self._buffer_depth,
                    self._buffer_snapshots,
                )
            ),
        }
