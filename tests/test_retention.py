"""Tests for RetentionManager — automated background pruning."""

from __future__ import annotations

import asyncio
import time

from ctrader_openapi.common.models import SpotTick
from ctrader_openapi.market_data.retention import RetentionManager
from ctrader_openapi.market_data.store import MarketDataStore

_BASE_TS = 1_700_000_000_000
_FAR_FUTURE_MS = 9_999_999_999_999


def _tick(i: int, ts_offset: int = 0) -> SpotTick:
    return SpotTick(
        symbol_id=1, symbol_name="EURUSD",
        bid=1.08500, ask=1.08502,
        timestamp_ms=_BASE_TS + ts_offset + i, account_id=0,
    )


class TestRetentionManager:
    async def test_run_once_prunes_old_ticks(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            # Store ticks with timestamps in the past (1 hour ago)
            now_ms = int(time.time() * 1000)
            old_ts = now_ms - 2 * 60 * 60 * 1000  # 2 hours ago
            old_ticks = [
                SpotTick(symbol_id=1, symbol_name="EURUSD",
                         bid=1.08500, ask=1.08502,
                         timestamp_ms=old_ts + i, account_id=0)
                for i in range(20)
            ]
            recent_ticks = [
                SpotTick(symbol_id=1, symbol_name="EURUSD",
                         bid=1.08500, ask=1.08502,
                         timestamp_ms=now_ms - 60_000 + i, account_id=0)
                for i in range(10)
            ]
            await store.store_ticks(old_ticks + recent_ticks)
            await store.flush()

            # Policy: keep ticks for 1 hour
            policy = {"ticks": 60 * 60 * 1000}
            mgr = RetentionManager(store, policy)
            results = await mgr.run_once()
            assert results["ticks"] == 20

            remaining = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=1000)
            assert len(remaining) == 10
        finally:
            await store.close()

    async def test_run_once_empty_store(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            policy = {"ticks": 60 * 60 * 1000}
            mgr = RetentionManager(store, policy)
            results = await mgr.run_once()
            assert results["ticks"] == 0
        finally:
            await store.close()

    async def test_run_once_multiple_tables(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            now_ms = int(time.time() * 1000)
            old_ts = now_ms - 2 * 60 * 60 * 1000
            from ctrader_openapi.common.models import Bar
            old_ticks = [
                SpotTick(symbol_id=1, symbol_name="EURUSD",
                         bid=1.08500, ask=1.08502,
                         timestamp_ms=old_ts + i, account_id=0)
                for i in range(10)
            ]
            old_bars = [
                Bar(symbol_id=1, symbol_name="EURUSD", period="M1",
                    open=1.08500, high=1.08560, low=1.08490, close=1.08540,
                    volume=100.0, timestamp_ms=old_ts + i * 60_000, account_id=0)
                for i in range(5)
            ]
            await store.store_ticks(old_ticks)
            await store.store_bars(old_bars)
            await store.flush()

            policy = {"ticks": 60 * 60 * 1000, "bars": 60 * 60 * 1000}
            mgr = RetentionManager(store, policy)
            results = await mgr.run_once()
            assert results["ticks"] == 10
            assert results["bars"] == 5
        finally:
            await store.close()

    async def test_start_and_stop(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            policy = {"ticks": 60 * 60 * 1000}
            mgr = RetentionManager(store, policy)
            await mgr.start(interval_seconds=1)
            assert mgr._task is not None
            assert not mgr._task.done()
            await mgr.stop()
            assert mgr._task is None
        finally:
            await store.close()

    async def test_stop_without_start_is_safe(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            policy = {"ticks": 60 * 60 * 1000}
            mgr = RetentionManager(store, policy)
            await mgr.stop()  # Should not raise
        finally:
            await store.close()

    async def test_policy_with_no_matching_data(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            # Policy for depth_events but we only have ticks
            from ctrader_openapi.common.models import SpotTick as ST
            await store.store_ticks([
                ST(symbol_id=1, symbol_name="EURUSD",
                   bid=1.08500, ask=1.08502,
                   timestamp_ms=int(time.time() * 1000) - 2 * 60 * 60 * 1000 + i,
                   account_id=0)
                for i in range(5)
            ])
            await store.flush()

            policy = {"depth_events": 60 * 60 * 1000}
            mgr = RetentionManager(store, policy)
            results = await mgr.run_once()
            assert results["depth_events"] == 0
        finally:
            await store.close()
