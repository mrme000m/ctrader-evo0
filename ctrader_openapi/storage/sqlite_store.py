"""SQLite-backed implementation of :class:`TickStore`."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.storage.tick_store import TickStore

logger = logging.getLogger(__name__)


class SQLiteTickStore(TickStore):
    """Disk-backed tick and bar store using SQLite.

    All blocking sqlite3 calls run on the default ``asyncio`` thread pool via
    :func:`asyncio.to_thread`.  The store can be used directly from async
    handlers without stalling the event loop.

    Parameters
    ----------
    path:
        Path to the SQLite database file.  ``":memory:"`` is supported for
        tests and ephemeral workloads.
    """

    def __init__(self, path: str | Path = "ctrader_ticks.db") -> None:
        self._path = str(path)
        self._conn: sqlite3.Connection | None = None
        if self._path == ":memory:":
            self._conn = self._create_connection()

    def _create_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _get_conn(self) -> sqlite3.Connection:
        if self._conn is not None:
            return self._conn
        return self._create_connection()

    def _init_schema_sync(self, conn: sqlite3.Connection) -> None:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS ticks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol_id INTEGER NOT NULL,
                account_id INTEGER NOT NULL DEFAULT 0,
                timestamp_ms INTEGER NOT NULL,
                bid REAL NOT NULL,
                ask REAL NOT NULL,
                symbol_name TEXT
            );
            CREATE INDEX IF NOT EXISTS idx_ticks_symbol_ts
                ON ticks(symbol_id, timestamp_ms);
            CREATE INDEX IF NOT EXISTS idx_ticks_account
                ON ticks(account_id);

            CREATE TABLE IF NOT EXISTS bars (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol_id INTEGER NOT NULL,
                account_id INTEGER NOT NULL DEFAULT 0,
                period TEXT NOT NULL,
                timestamp_ms INTEGER NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                volume REAL NOT NULL,
                symbol_name TEXT
            );
            CREATE UNIQUE INDEX IF NOT EXISTS idx_bars_symbol_period_ts
                ON bars(symbol_id, period, timestamp_ms);
            CREATE INDEX IF NOT EXISTS idx_bars_account
                ON bars(account_id);

            CREATE TABLE IF NOT EXISTS depth_quotes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol_id INTEGER NOT NULL,
                account_id INTEGER NOT NULL DEFAULT 0,
                quote_id INTEGER NOT NULL,
                type TEXT NOT NULL,
                price REAL NOT NULL,
                size REAL NOT NULL,
                timestamp_ms INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_depth_symbol_ts
                ON depth_quotes(symbol_id, timestamp_ms);
            CREATE INDEX IF NOT EXISTS idx_depth_account
                ON depth_quotes(account_id);
            """
        )
        conn.commit()

    async def _init_schema(self) -> None:
        await asyncio.to_thread(self._init_schema_sync, self._get_conn())

    async def _ensure_schema(self) -> None:
        if not getattr(self, "_schema_ready", False):
            await self._init_schema()
            self._schema_ready = True

    async def store_tick(self, tick: SpotTick) -> None:
        await self._ensure_schema()

        def _insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO ticks (symbol_id, account_id, timestamp_ms, bid, ask, symbol_name)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    tick.symbol_id,
                    tick.account_id,
                    tick.timestamp_ms,
                    tick.bid,
                    tick.ask,
                    tick.symbol_name,
                ),
            )
            conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def store_bar(self, bar: Bar) -> None:
        await self._ensure_schema()

        def _insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO bars (symbol_id, account_id, period, timestamp_ms,
                                  open, high, low, close, volume, symbol_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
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
                ),
            )
            conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def store_ticks(self, ticks: Sequence[SpotTick]) -> None:
        if not ticks:
            return
        await self._ensure_schema()

        def _insert(conn: sqlite3.Connection) -> None:
            conn.executemany(
                """
                INSERT INTO ticks (symbol_id, account_id, timestamp_ms, bid, ask, symbol_name)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        t.symbol_id,
                        t.account_id,
                        t.timestamp_ms,
                        t.bid,
                        t.ask,
                        t.symbol_name,
                    )
                    for t in ticks
                ],
            )
            conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def store_bars(self, bars: Sequence[Bar]) -> None:
        if not bars:
            return
        await self._ensure_schema()

        def _insert(conn: sqlite3.Connection) -> None:
            conn.executemany(
                """
                INSERT INTO bars (symbol_id, account_id, period, timestamp_ms,
                                  open, high, low, close, volume, symbol_name)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                [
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
                ],
            )
            conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def store_depth_quote(self, quote: DepthQuote) -> None:
        await self._ensure_schema()

        def _insert(conn: sqlite3.Connection) -> None:
            conn.execute(
                """
                INSERT INTO depth_quotes (symbol_id, account_id, quote_id,
                                          type, price, size, timestamp_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    quote.symbol_id,
                    quote.account_id,
                    quote.quote_id,
                    quote.type,
                    quote.price,
                    quote.size,
                    int(time.time() * 1000),
                ),
            )
            conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def store_depth_quotes(self, quotes: Sequence[DepthQuote]) -> None:
        if not quotes:
            return
        await self._ensure_schema()
        now_ms = int(time.time() * 1000)

        def _insert(conn: sqlite3.Connection) -> None:
            conn.executemany(
                """
                INSERT INTO depth_quotes (symbol_id, account_id, quote_id,
                                          type, price, size, timestamp_ms)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                [
                    (
                        q.symbol_id,
                        q.account_id,
                        q.quote_id,
                        q.type,
                        q.price,
                        q.size,
                        now_ms,
                    )
                    for q in quotes
                ],
            )
            conn.commit()

        await asyncio.to_thread(_insert, self._get_conn())

    async def get_depth_quotes(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
        account_id: int | None = None,
    ) -> list[DepthQuote]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[DepthQuote]:
            sql = """
                SELECT symbol_id, account_id, quote_id, type, price, size, timestamp_ms
                FROM depth_quotes
                WHERE symbol_id = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
            """
            params: list[Any] = [symbol_id, from_timestamp_ms, to_timestamp_ms]
            if account_id is not None:
                sql += " AND account_id = ?"
                params.append(account_id)
            sql += " ORDER BY timestamp_ms LIMIT ?"
            params.append(limit)
            rows = conn.execute(sql, params).fetchall()
            return [
                DepthQuote(
                    quote_id=row["quote_id"],
                    symbol_id=row["symbol_id"],
                    type=row["type"],
                    price=row["price"],
                    size=row["size"],
                    account_id=row["account_id"],
                )
                for row in rows
            ]

        return await asyncio.to_thread(_fetch, self._get_conn())

    async def get_ticks(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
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
            sql += " ORDER BY timestamp_ms LIMIT ?"
            params.append(limit)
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
        limit: int = 10000,
        account_id: int | None = None,
    ) -> list[Bar]:
        await self._ensure_schema()

        def _fetch(conn: sqlite3.Connection) -> list[Bar]:
            sql = """
                SELECT symbol_id, account_id, period, timestamp_ms,
                       open, high, low, close, volume, symbol_name
                FROM bars
                WHERE symbol_id = ? AND period = ? AND timestamp_ms >= ? AND timestamp_ms <= ?
            """
            params: list[Any] = [symbol_id, period, from_timestamp_ms, to_timestamp_ms]
            if account_id is not None:
                sql += " AND account_id = ?"
                params.append(account_id)
            sql += " ORDER BY timestamp_ms LIMIT ?"
            params.append(limit)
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

    async def delete_older_than(
        self, timestamp_ms: int, table: str | None = None, max_delete: int = 0
    ) -> int:
        await self._ensure_schema()

        def _delete(conn: sqlite3.Connection) -> int:
            tables = []
            if table is not None:
                tables.append(table)
            else:
                tables = ["ticks", "bars", "depth_quotes"]

            total = 0
            for tbl in tables:
                if tbl not in ("ticks", "bars", "depth_quotes"):
                    continue
                col = "timestamp_ms"
                # Chunked delete to avoid long WAL locks.
                if max_delete > 0:
                    # SQLite supports DELETE ... LIMIT only when compiled with
                    # SQLITE_ENABLE_UPDATE_DELETE_LIMIT.  Fall back to a sub-query
                    # against rowid which works on all builds.
                    cur = conn.execute(
                        f"""
                        DELETE FROM {tbl}
                        WHERE rowid IN (
                            SELECT rowid FROM {tbl}
                            WHERE {col} < ?
                            ORDER BY {col}
                            LIMIT ?
                        )
                        """,
                        (timestamp_ms, max_delete),
                    )
                else:
                    cur = conn.execute(
                        f"DELETE FROM {tbl} WHERE {col} < ?", (timestamp_ms,)
                    )
                total += cur.rowcount
            conn.commit()
            return total

        return await asyncio.to_thread(_delete, self._get_conn())

    async def close(self) -> None:
        if self._conn is not None:

            def _close(conn: sqlite3.Connection) -> None:
                conn.close()

            await asyncio.to_thread(_close, self._conn)
            self._conn = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "type": "SQLiteTickStore",
            "path": self._path,
        }
