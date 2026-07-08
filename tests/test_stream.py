"""Tests for MarketDataStream — historical replay + live tail."""

from __future__ import annotations

import asyncio

from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.common.models import Bar, SpotTick
from ctrader_openapi.market_data.store import MarketDataStore
from ctrader_openapi.market_data.stream import MarketDataStream

_BASE_TS = 1_700_000_000_000
_FAR_FUTURE_MS = 9_999_999_999_999


def _tick(i: int, symbol_id: int = 1) -> SpotTick:
    return SpotTick(
        symbol_id=symbol_id, symbol_name="EURUSD",
        bid=1.08500 + i * 0.00001, ask=1.08502 + i * 0.00001,
        timestamp_ms=_BASE_TS + i, account_id=0,
    )


def _bar(i: int, symbol_id: int = 1) -> Bar:
    return Bar(
        symbol_id=symbol_id, symbol_name="EURUSD", period="M1",
        open=1.08500, high=1.08560, low=1.08490, close=1.08540,
        volume=float(i + 1), timestamp_ms=_BASE_TS + i * 60_000, account_id=0,
    )


class TestMarketDataStream:
    async def test_stream_ticks_replay(self) -> None:
        store = MarketDataStore(":memory:")
        bus = AsyncEventBus()
        try:
            await store.store_ticks([_tick(i) for i in range(20)])
            await store.flush()

            stream = MarketDataStream(store, bus)
            collected: list[SpotTick] = []
            async for tick in stream.stream_ticks(1, _BASE_TS, _BASE_TS + 20):
                collected.append(tick)
            assert len(collected) == 20
            assert collected[0].timestamp_ms == _BASE_TS
        finally:
            await store.close()

    async def test_stream_ticks_empty_range(self) -> None:
        store = MarketDataStore(":memory:")
        bus = AsyncEventBus()
        try:
            stream = MarketDataStream(store, bus)
            collected: list[SpotTick] = []
            async for tick in stream.stream_ticks(999, 0, _FAR_FUTURE_MS):
                collected.append(tick)
            assert collected == []
        finally:
            await store.close()

    async def test_stream_bars_replay(self) -> None:
        store = MarketDataStore(":memory:")
        bus = AsyncEventBus()
        try:
            await store.store_bars([_bar(i) for i in range(10)])
            await store.flush()

            stream = MarketDataStream(store, bus)
            collected: list[Bar] = []
            async for bar in stream.stream_bars(1, "M1", _BASE_TS, _FAR_FUTURE_MS):
                collected.append(bar)
            assert len(collected) == 10
        finally:
            await store.close()

    async def test_stream_ticks_with_live_tail(self) -> None:
        store = MarketDataStore(":memory:")
        bus = AsyncEventBus()
        try:
            await store.store_ticks([_tick(i) for i in range(5)])
            await store.flush()

            stream = MarketDataStream(store, bus)
            collected: list[SpotTick] = []

            async def consume() -> None:
                async for tick in stream.stream_ticks(1, _BASE_TS, _BASE_TS + 5, tail=True):
                    collected.append(tick)
                    if len(collected) >= 7:
                        break

            async def publish_live() -> None:
                await asyncio.sleep(0.1)
                for i in range(5, 8):
                    await bus.publish(_tick(i))
                    await asyncio.sleep(0.05)

            await asyncio.gather(consume(), publish_live())
            # 5 stored + at least some live
            assert len(collected) >= 5
        finally:
            await store.close()

    async def test_stream_ticks_batch_size(self) -> None:
        store = MarketDataStore(":memory:")
        bus = AsyncEventBus()
        try:
            await store.store_ticks([_tick(i) for i in range(50)])
            await store.flush()

            stream = MarketDataStream(store, bus)
            collected: list[SpotTick] = []
            async for tick in stream.stream_ticks(1, _BASE_TS, _BASE_TS + 50, batch_size=10):
                collected.append(tick)
            assert len(collected) == 50
        finally:
            await store.close()
