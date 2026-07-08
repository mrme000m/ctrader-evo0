"""MarketDataStream — replay historical data then transition to live tail."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.market_data.store import MarketDataStore

_FAR_FUTURE_MS = 9_999_999_999_999


class MarketDataStream:
    """Stream data from storage, optionally tailing live events via AsyncEventBus."""

    def __init__(self, store: MarketDataStore, bus: AsyncEventBus) -> None:
        self.store = store
        self.bus = bus

    async def stream_ticks(
        self,
        symbol_id: int,
        from_ms: int,
        to_ms: int | None = None,
        tail: bool = False,
        batch_size: int = 1000,
    ) -> AsyncIterator[SpotTick]:
        to_ms = to_ms or _FAR_FUTURE_MS
        live_queue: asyncio.Queue[SpotTick] | None = None
        pump_task: asyncio.Task[None] | None = None

        if tail:
            live_queue = asyncio.Queue(maxsize=10_000)
            pump_task = asyncio.create_task(
                self._pump_events(SpotTick, symbol_id, live_queue)
            )

        try:
            last_ts = 0
            offset = 0
            while True:
                batch = await self.store.get_ticks(
                    symbol_id, from_ms, to_ms, limit=batch_size, offset=offset
                )
                if not batch:
                    break
                for tick in batch:
                    yield tick
                last_ts = batch[-1].timestamp_ms
                offset += len(batch)
                if len(batch) < batch_size:
                    break

            if not tail or live_queue is None:
                return
            async for tick in self._drain_live(live_queue, last_ts):
                yield tick
        finally:
            if pump_task is not None:
                pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump_task

    async def stream_bars(
        self,
        symbol_id: int,
        period: str,
        from_ms: int,
        to_ms: int | None = None,
        tail: bool = False,
        batch_size: int = 1000,
    ) -> AsyncIterator[Bar]:
        to_ms = to_ms or _FAR_FUTURE_MS
        live_queue: asyncio.Queue[Bar] | None = None
        pump_task: asyncio.Task[None] | None = None

        if tail:
            live_queue = asyncio.Queue(maxsize=10_000)

            async def _filter_bar(event: Any) -> None:
                payload = event.payload if hasattr(event, "payload") else event
                if (
                    isinstance(payload, Bar)
                    and payload.symbol_id == symbol_id
                    and payload.period == period
                ):
                    await live_queue.put(payload)

            self.bus.subscribe(Bar, _filter_bar)
            pump_task = asyncio.create_task(self._keep_alive())

        try:
            last_ts = 0
            offset = 0
            while True:
                batch = await self.store.get_bars(
                    symbol_id, period, from_ms, to_ms, limit=batch_size, offset=offset
                )
                if not batch:
                    break
                for bar in batch:
                    yield bar
                last_ts = batch[-1].timestamp_ms
                offset += len(batch)
                if len(batch) < batch_size:
                    break

            if not tail or live_queue is None:
                return
            async for bar in self._drain_live(live_queue, last_ts):
                yield bar
        finally:
            if pump_task is not None:
                pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump_task

    async def stream_book_updates(
        self,
        symbol_id: int,
        from_ms: int,
        to_ms: int | None = None,
        tail: bool = False,
        batch_size: int = 1000,
    ) -> AsyncIterator[Any]:
        to_ms = to_ms or _FAR_FUTURE_MS
        live_queue: asyncio.Queue[DepthQuote] | None = None
        pump_task: asyncio.Task[None] | None = None

        if tail:
            live_queue = asyncio.Queue(maxsize=10_000)

            async def _filter_depth(event: Any) -> None:
                payload = event.payload if hasattr(event, "payload") else event
                if isinstance(payload, DepthQuote) and payload.symbol_id == symbol_id:
                    await live_queue.put(payload)

            self.bus.subscribe(DepthQuote, _filter_depth)
            pump_task = asyncio.create_task(self._keep_alive())

        try:
            last_ts = 0
            offset = 0
            while True:
                batch = await self.store.get_depth_quotes(
                    symbol_id, from_ms, to_ms, limit=batch_size, offset=offset
                )
                if not batch:
                    break
                for depth in batch:
                    yield depth
                last_ts = batch[-1].timestamp_ms
                offset += len(batch)
                if len(batch) < batch_size:
                    break

            if not tail or live_queue is None:
                return
            async for depth in self._drain_live(live_queue, last_ts):
                yield depth
        finally:
            if pump_task is not None:
                pump_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await pump_task

    async def _pump_events(
        self, event_type: type, symbol_id: int, queue: asyncio.Queue
    ) -> None:
        async def _handler(event: Any) -> None:
            payload = event.payload if hasattr(event, "payload") else event
            if isinstance(payload, event_type) and payload.symbol_id == symbol_id:
                try:
                    queue.put_nowait(payload)
                except asyncio.QueueFull:
                    pass

        self.bus.subscribe(event_type, _handler)
        await asyncio.Event().wait()

    async def _keep_alive(self) -> None:
        await asyncio.Event().wait()

    async def _drain_live(
        self, queue: asyncio.Queue, last_ts: int
    ) -> AsyncIterator[Any]:
        while True:
            event = await queue.get()
            ts = getattr(event, "timestamp_ms", 0)
            if ts > last_ts:
                yield event
