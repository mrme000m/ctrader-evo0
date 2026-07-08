"""Tests for DataQueryService — read facade over MarketDataStore + live state."""

from __future__ import annotations

import time

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.store import MarketDataStore

_FAR_FUTURE_MS = 9_999_999_999_999
_BASE_TS = 1_700_000_000_000


def _tick(i: int, symbol_id: int = 1, bid: float = 0, ask: float = 0) -> SpotTick:
    return SpotTick(
        symbol_id=symbol_id, symbol_name="EURUSD",
        bid=bid or (1.08500 + i * 0.00001),
        ask=ask or (1.08502 + i * 0.00001),
        timestamp_ms=_BASE_TS + i, account_id=0,
    )


def _bar(i: int, symbol_id: int = 1, period: str = "M1",
         close: float = 1.08540) -> Bar:
    return Bar(
        symbol_id=symbol_id, symbol_name="EURUSD", period=period,
        open=1.08500, high=1.08560, low=1.08490, close=close,
        volume=float(i + 1), timestamp_ms=_BASE_TS + i * 60_000, account_id=0,
    )


class TestDataQueryService:
    async def test_current_price_from_live_tick(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            live_tick = _tick(0, bid=1.08500, ask=1.08520)
            svc = DataQueryService(store, live_ticks={1: live_tick}, live_books={})
            price = await svc.current_price(1)
            assert price is not None
            assert price.bid == 1.08500
            assert price.ask == 1.08520
            assert abs(price.spread - 0.00020) < 1e-9
            assert abs(price.mid - 1.08510) < 1e-9
        finally:
            await store.close()

    async def test_current_price_from_store_when_no_live(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_tick(_tick(0, bid=1.08500, ask=1.08520))
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            price = await svc.current_price(1)
            assert price is not None
            assert price.bid == 1.08500
        finally:
            await store.close()

    async def test_current_price_returns_none_for_unknown_symbol(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            svc = DataQueryService(store, live_ticks={}, live_books={})
            price = await svc.current_price(999)
            assert price is None
        finally:
            await store.close()

    async def test_current_book_from_live_builder(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bb = OrderBookBuilder(symbol_id=1)
            bb.apply_event(DepthQuote(
                quote_id=1, symbol_id=1, type="BID",
                price=1.08500, size=100_000.0, account_id=0,
                timestamp_ms=_BASE_TS,
            ))
            bb.apply_event(DepthQuote(
                quote_id=2, symbol_id=1, type="ASK",
                price=1.08520, size=120_000.0, account_id=0,
                timestamp_ms=_BASE_TS,
            ))
            svc = DataQueryService(store, live_ticks={}, live_books={1: bb})
            book = await svc.current_book(1)
            assert book is not None
            assert len(book.bids) == 1
            assert len(book.asks) == 1
            assert book.bids[0][0] == 1.08500
            assert book.asks[0][0] == 1.08520
        finally:
            await store.close()

    async def test_current_book_from_store_snapshot(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_book_snapshot(
                1, [(1.08500, 100_000.0)], [(1.08520, 120_000.0)],
                _BASE_TS, account_id=0,
            )
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            book = await svc.current_book(1)
            assert book is not None
            assert book.bids[0][0] == 1.08500
            assert book.bids[0][1] == 100_000.0
        finally:
            await store.close()

    async def test_current_bar(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_bars([_bar(i) for i in range(5)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            bar = await svc.current_bar(1, "M1")
            assert bar is not None
            assert bar.timestamp_ms == _BASE_TS + 4 * 60_000
        finally:
            await store.close()

    async def test_tick_history(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(20)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            ticks = await svc.tick_history(1, _BASE_TS, _BASE_TS + 10, limit=5)
            assert len(ticks) == 5
        finally:
            await store.close()

    async def test_bar_history(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_bars([_bar(i) for i in range(10)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            bars = await svc.bar_history(1, "M1", _BASE_TS, _FAR_FUTURE_MS, limit=5)
            assert len(bars) == 5
        finally:
            await store.close()

    async def test_vwap(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            # All ticks have same bid=1.08500+i*0.00001, ask=1.08502+i*0.00001
            await store.store_ticks([_tick(i) for i in range(10)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            vwap = await svc.vwap(1, _BASE_TS, _BASE_TS + 10)
            assert vwap is not None
            assert vwap > 1.085
            assert vwap < 1.086
        finally:
            await store.close()

    async def test_vwap_returns_none_for_empty(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            svc = DataQueryService(store, live_ticks={}, live_books={})
            vwap = await svc.vwap(999, 0, _FAR_FUTURE_MS)
            assert vwap is None
        finally:
            await store.close()

    async def test_tick_statistics(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(50)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            stats = await svc.tick_statistics(1, _BASE_TS, _BASE_TS + 50)
            assert stats is not None
            assert stats.tick_count == 50
            assert stats.ticks_per_second > 0
            assert stats.bid_min < stats.bid_max
            assert stats.ask_min < stats.ask_max
            assert stats.spread_min >= 0
            assert stats.vwap > 0
        finally:
            await store.close()

    async def test_tick_statistics_returns_none_for_empty(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            svc = DataQueryService(store, live_ticks={}, live_books={})
            stats = await svc.tick_statistics(999, 0, _FAR_FUTURE_MS)
            assert stats is None
        finally:
            await store.close()

    async def test_data_coverage(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(10)])
            await store.store_bars([_bar(i) for i in range(5)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            cov = await svc.data_coverage(1)
            assert cov is not None
            assert cov.tick_count >= 10
            assert cov.bar_counts.get("M1", 0) >= 5
        finally:
            await store.close()

    async def test_available_symbols(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i, symbol_id=1) for i in range(5)])
            await store.store_ticks([_tick(i, symbol_id=2) for i in range(3)])
            await store.flush()
            svc = DataQueryService(store, live_ticks={}, live_books={})
            symbols = await svc.available_symbols()
            ids = {s.symbol_id for s in symbols}
            assert 1 in ids
            assert 2 in ids
        finally:
            await store.close()
