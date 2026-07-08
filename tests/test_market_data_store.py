"""Tests for the new batched MarketDataStore.

Validates the corrected design patterns:
- Cached single connection (no per-call leak)
- Batched writes in one transaction
- Buffer bounds (cap_size backpressure)
- Serialized DB access via threading.Lock
- Schema versioning with PRAGMA user_version
- UPSERT semantics for bars
- Top-of-book denormalized columns in snapshots
"""

from __future__ import annotations

import asyncio
from typing import Any

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.market_data.store import MarketDataStore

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


class TestMarketDataStore:
    async def test_basic_round_trip(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_tick(_tick(0))
            await store.store_bar(_bar(0))
            await store.store_depth_quote(_depth(0))
            await store.flush()

            ticks = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=100)
            bars = await store.get_bars(1, "M1", 0, _FAR_FUTURE_MS, limit=100)
            depth = await store.get_depth_quotes(1, 0, _FAR_FUTURE_MS, limit=100)
            assert len(ticks) == 1
            assert len(bars) == 1
            assert len(depth) == 1
        finally:
            await store.close()

    async def test_concurrent_writes(self) -> None:
        store = MarketDataStore(":memory:")
        n = 300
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
            await store.flush()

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

    async def test_cap_backpressure(self) -> None:
        """Very small cap forces immediate flush, preventing OOM."""
        store = MarketDataStore(":memory:", flush_batch_size=10_000, cap_size=5)
        try:
            for i in range(20):
                await store.store_tick(_tick(i))
            # cap=5 => every store_tick after the first 5 should have flushed.
            assert len(store._buffer_ticks.rows) < 5
            ticks = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=100_000)
            assert len(ticks) == 20
        finally:
            await store.close()

    async def test_bar_upsert(self) -> None:
        """Writing the same bar twice updates in place (not ignored)."""
        store = MarketDataStore(":memory:")
        try:
            bar1 = Bar(
                symbol_id=1,
                symbol_name="EURUSD",
                period="M1",
                open=1.08,
                high=1.09,
                low=1.07,
                close=1.085,
                volume=100.0,
                timestamp_ms=1_700_000_000_000,
            )
            bar2 = Bar(
                symbol_id=1,
                symbol_name="EURUSD",
                period="M1",
                open=1.08,
                high=1.10,
                low=1.07,
                close=1.088,
                volume=200.0,
                timestamp_ms=1_700_000_000_000,
            )
            await store.store_bar(bar1)
            await store.store_bar(bar2)
            await store.flush()

            bars = await store.get_bars(1, "M1", 0, _FAR_FUTURE_MS, limit=10)
            assert len(bars) == 1
            assert bars[0].high == 1.10
            assert bars[0].close == 1.088
            assert bars[0].volume == 200.0
        finally:
            await store.close()

    async def test_book_snapshot_top_of_book(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bids = [(1.08500, 100000.0), (1.08490, 150000.0)]
            asks = [(1.08520, 120000.0), (1.08530, 80000.0)]
            await store.store_book_snapshot(
                symbol_id=1,
                bids=bids,
                asks=asks,
                timestamp_ms=1_700_000_000_000,
            )
            await store.flush()

            # Use raw query to verify denormalized columns
            def _query(conn: Any) -> Any:
                with store._db_lock:
                    row = conn.execute(
                        "SELECT best_bid, best_ask, spread, total_bid_volume, "
                        "total_ask_volume, depth_levels FROM book_snapshots "
                        "WHERE symbol_id = 1"
                    ).fetchone()
                return row

            row = await asyncio.to_thread(_query, store._get_conn())
            assert row["best_bid"] == 1.08500
            assert row["best_ask"] == 1.08520
            assert abs(row["spread"] - 0.00020) < 1e-9
            assert row["total_bid_volume"] == 250000.0
            assert row["total_ask_volume"] == 200000.0
            assert row["depth_levels"] == 2
        finally:
            await store.close()

    async def test_prune_with_whitelist(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(50)])
            await store.flush()
            deleted = await store.prune(
                "ticks", older_than_ms=1_700_000_000_000 + 25, max_delete=10
            )
            assert deleted == 10
            remaining = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=1000)
            assert len(remaining) == 40
        finally:
            await store.close()

    async def test_prune_rejects_bad_table(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store._ensure_schema()
            try:
                await store.prune("bad_table", older_than_ms=0)
                raise AssertionError("Expected ValueError")
            except ValueError as exc:
                assert "Unsupported table" in str(exc)
        finally:
            await store.close()
