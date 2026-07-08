"""Unit tests for the SQLite tick/bar/depth store.

No live cTrader connection required. These focus on the write-path
serialization guard (``SQLiteTickStore._db_lock``) that protects the
single shared ``sqlite3.Connection`` against concurrent
``asyncio.to_thread`` dispatch from the default ``ThreadPoolExecutor``.

Without that lock, high-concurrency writes interleave ``execute``/``commit``
on the shared connection object and raise ``sqlite3.OperationalError`` or
silently drop rows.
"""

from __future__ import annotations

import asyncio

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.storage.sqlite_store import SQLiteTickStore

_FAR_FUTURE_MS = 9_999_999_999_999


def _tick(i: int, symbol_id: int = 1) -> SpotTick:
    return SpotTick(
        symbol_id=symbol_id,
        symbol_name="EURUSD",
        bid=1.08500 + i * 0.00001,
        ask=1.08502 + i * 0.00001,
        timestamp_ms=1_700_000_000_000 + i,
        account_id=0,
    )


def _bar(i: int, symbol_id: int = 1, period: str = "M1") -> Bar:
    return Bar(
        symbol_id=symbol_id,
        symbol_name="EURUSD",
        period=period,
        open=1.08500,
        high=1.08560,
        low=1.08490,
        close=1.08540,
        volume=float(i),
        timestamp_ms=1_700_000_000_000 + i * 60_000,
        account_id=0,
    )


def _depth(i: int, symbol_id: int = 1) -> DepthQuote:
    return DepthQuote(
        quote_id=1000 + i,
        symbol_id=symbol_id,
        type="BID" if i % 2 == 0 else "ASK",
        price=1.08500 + i * 0.00001,
        size=float(100_000 * ((i % 5) + 1)),
        account_id=0,
        timestamp_ms=1_700_000_000_000 + i,
    )


class TestSQLiteTickStore:
    async def test_basic_round_trip(self) -> None:
        store = SQLiteTickStore(":memory:")
        try:
            await store.store_tick(_tick(0))
            await store.store_bar(_bar(0))
            await store.store_depth_quote(_depth(0))

            ticks = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=100)
            bars = await store.get_bars(1, "M1", 0, _FAR_FUTURE_MS, limit=100)
            depth = await store.get_depth_quotes(1, 0, _FAR_FUTURE_MS, limit=100)
            assert len(ticks) == 1
            assert len(bars) == 1
            assert len(depth) == 1
        finally:
            await store.close()

    async def test_concurrent_writes_are_serialized(self) -> None:
        """High-concurrency writes must not raise or lose rows.

        Drives the single shared ``:memory:`` connection from many worker
        threads at once. Without ``_write_lock`` this fails with
        ``sqlite3.OperationalError`` and/or row loss.
        """
        store = SQLiteTickStore(":memory:")
        n = 400
        try:

            async def write_batch(start: int) -> None:
                await store.store_ticks([_tick(start + k) for k in range(10)])

            async def write_tick(i: int) -> None:
                await store.store_tick(_tick(i))

            async def write_bar(i: int) -> None:
                await store.store_bar(_bar(i))

            async def write_depth(i: int) -> None:
                await store.store_depth_quote(_depth(i))

            tasks = []
            for i in range(n):
                if i % 4 == 0:
                    tasks.append(write_batch(i * 10))
                elif i % 4 == 1:
                    tasks.append(write_tick(i))
                elif i % 4 == 2:
                    tasks.append(write_bar(i))
                else:
                    tasks.append(write_depth(i))

            results = await asyncio.gather(*tasks, return_exceptions=True)
            errors = [r for r in results if isinstance(r, BaseException)]
            assert not errors, f"{len(errors)} write tasks failed: {errors[:3]}"

            batch_count = sum(1 for i in range(n) if i % 4 == 0)
            single_count = sum(1 for i in range(n) if i % 4 == 1)
            bar_count = sum(1 for i in range(n) if i % 4 == 2)
            depth_count = sum(1 for i in range(n) if i % 4 == 3)

            ticks = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=100_000)
            bars = await store.get_bars(1, "M1", 0, _FAR_FUTURE_MS, limit=100_000)
            depth = await store.get_depth_quotes(1, 0, _FAR_FUTURE_MS, limit=100_000)
            assert len(ticks) == batch_count * 10 + single_count
            assert len(bars) == bar_count
            assert len(depth) == depth_count
        finally:
            await store.close()

    async def test_concurrent_reads_during_writes(self) -> None:
        store = SQLiteTickStore(":memory:")
        try:

            async def writer() -> None:
                for i in range(100):
                    await store.store_tick(_tick(i))

            async def reader() -> None:
                for _ in range(100):
                    await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=1000)

            results = await asyncio.gather(writer(), reader(), reader(), return_exceptions=True)
            assert not any(isinstance(r, BaseException) for r in results)
        finally:
            await store.close()

    async def test_retention_chunked_delete(self) -> None:
        store = SQLiteTickStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(50)])
            deleted = await store.delete_older_than(
                1_700_000_000_000 + 25, table="ticks", max_delete=10
            )
            assert deleted == 10
            remaining = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=1000)
            assert len(remaining) == 40
        finally:
            await store.close()
