"""DataQueryService — read facade for the market data layer.

Combines SQLite queries with live in-memory state (last tick, current order
book) for complete point-in-time snapshots.  When an ``AsyncEventBus`` is
provided, the service subscribes to ``DepthQuote`` events to maintain live
order books automatically.
"""

from __future__ import annotations

import time
from typing import Any

from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.models import (
    BookSnapshot,
    DataCoverage,
    PriceSnapshot,
    SymbolRegistryEntry,
    TickStatistics,
)
from ctrader_openapi.market_data.store import MarketDataStore
from ctrader_openapi.storage.aggregator import aggregate_ticks_to_bars


class DataQueryService:
    """High-level read-only service composing MarketDataStore + live state."""

    def __init__(
        self,
        store: MarketDataStore,
        live_ticks: dict[int, SpotTick],
        live_books: dict[int, OrderBookBuilder],
        bus: AsyncEventBus | None = None,
    ) -> None:
        self.store = store
        self.live_ticks = live_ticks
        self.live_books = live_books
        self._bus = bus
        self._depth_handler = None

        if bus is not None:
            async def _on_depth(event: Any) -> None:
                if isinstance(event, DepthQuote):
                    book = self.live_books.get(event.symbol_id)
                    if book is None:
                        book = OrderBookBuilder(symbol_id=event.symbol_id)
                        self.live_books[event.symbol_id] = book
                    book.apply_event(event)

            bus.subscribe(DepthQuote, _on_depth)
            self._depth_handler = _on_depth

    async def current_price(self, symbol_id: int) -> PriceSnapshot | None:
        tick = self.live_ticks.get(symbol_id)
        if tick is None:
            tick = await self.store.get_latest_tick(symbol_id)
        if tick is None:
            return None
        spread = tick.ask - tick.bid if tick.ask >= tick.bid else 0.0
        return PriceSnapshot(
            symbol_id=tick.symbol_id,
            symbol_name=tick.symbol_name,
            bid=tick.bid,
            ask=tick.ask,
            spread=spread,
            mid=(tick.bid + tick.ask) / 2,
            timestamp_ms=tick.timestamp_ms,
        )

    async def current_book(self, symbol_id: int) -> BookSnapshot | None:
        book = self.live_books.get(symbol_id)
        if book is not None:
            return book.snapshot(int(time.time() * 1000))
        return await self.store.get_latest_book_snapshot(symbol_id)

    async def current_bar(self, symbol_id: int, period: str) -> Bar | None:
        return await self.store.get_latest_bar(symbol_id, period)

    async def tick_history(
        self, symbol_id: int, from_ms: int, to_ms: int, limit: int = 10_000
    ) -> list[SpotTick]:
        return await self.store.get_ticks(symbol_id, from_ms, to_ms, limit=limit)

    async def bar_history(
        self, symbol_id: int, period: str, from_ms: int, to_ms: int, limit: int = 10_000
    ) -> list[Bar]:
        return await self.store.get_bars(symbol_id, period, from_ms, to_ms, limit=limit)

    async def depth_history(
        self, symbol_id: int, from_ms: int, to_ms: int, limit: int = 10_000
    ) -> list[Any]:
        return await self.store.get_depth_quotes(symbol_id, from_ms, to_ms, limit=limit)

    async def bars_from_ticks(
        self, symbol_id: int, period: str, from_ms: int, to_ms: int
    ) -> list[Bar]:
        ticks = await self.store.get_ticks(symbol_id, from_ms, to_ms, limit=50_000)
        if not ticks:
            return []
        return aggregate_ticks_to_bars(ticks, period)

    async def vwap(self, symbol_id: int, from_ms: int, to_ms: int) -> float | None:
        return await self.store.get_vwap(symbol_id, from_ms, to_ms)

    async def tick_statistics(
        self, symbol_id: int, from_ms: int, to_ms: int
    ) -> TickStatistics | None:
        raw = await self.store.get_tick_statistics(symbol_id, from_ms, to_ms)
        if raw is None:
            return None
        tick_count = int(raw["tick_count"])
        duration_s = max(1, (to_ms - from_ms) / 1000)
        spread_min = float(raw["spread_min"]) if raw["spread_min"] is not None else 0.0
        spread_max = float(raw["spread_max"]) if raw["spread_max"] is not None else 0.0
        spread_mean = float(raw["spread_mean"]) if raw["spread_mean"] is not None else 0.0
        return TickStatistics(
            symbol_id=symbol_id,
            from_ms=from_ms,
            to_ms=to_ms,
            tick_count=tick_count,
            ticks_per_second=tick_count / duration_s,
            bid_min=float(raw["bid_min"]),
            bid_max=float(raw["bid_max"]),
            bid_mean=float(raw["bid_mean"]),
            ask_min=float(raw["ask_min"]),
            ask_max=float(raw["ask_max"]),
            ask_mean=float(raw["ask_mean"]),
            spread_min=spread_min,
            spread_max=spread_max,
            spread_mean=spread_mean,
            vwap=float(raw["vwap"]),
        )

    async def data_coverage(self, symbol_id: int) -> DataCoverage | None:
        raw = await self.store.get_data_coverage(symbol_id)
        name = await self.store.get_symbol_name(symbol_id)
        if name is None:
            name = str(symbol_id)
        return DataCoverage(
            symbol_id=symbol_id,
            symbol_name=name,
            tick_range=raw.get("tick_range"),
            tick_count=raw.get("tick_count", 0),
            bar_ranges=raw.get("bar_ranges", {}),
            bar_counts=raw.get("bar_counts", {}),
            depth_range=raw.get("depth_range"),
            depth_count=raw.get("depth_count", 0),
            snapshot_count=raw.get("snapshot_count", 0),
        )

    async def available_symbols(self) -> list[SymbolRegistryEntry]:
        rows = await self.store.get_available_symbols()
        return [SymbolRegistryEntry.from_db_row(r) for r in rows]
