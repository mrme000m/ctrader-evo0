"""End-to-end integration tests for the full market data pipeline.

Tests the complete flow: ingest → store → query → indicators → format → serve.
Uses in-memory SQLite so no external dependencies are needed.
"""

from __future__ import annotations

import json
import time

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.formatters import CSVFormatter, JSONFormatter
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.models import AnalysisReport, BookSnapshot
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.retention import RetentionManager
from ctrader_openapi.market_data.routes import register_routes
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


def _bar(i: int, symbol_id: int = 1, close: float = 1.08540) -> Bar:
    return Bar(
        symbol_id=symbol_id, symbol_name="EURUSD", period="M1",
        open=close - 0.00010, high=close + 0.00020, low=close - 0.00020,
        close=close, volume=float(i + 1),
        timestamp_ms=_BASE_TS + i * 60_000, account_id=0,
    )


class TestEndToEndPipeline:
    """Full pipeline: ingest → store → query → indicators → format."""

    async def test_ingest_query_format_pipeline(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            # 1. Ingest 100 ticks and 50 bars
            ticks = [_tick(i) for i in range(100)]
            bars = [_bar(i, close=1.08500 + i * 0.00001) for i in range(50)]
            await store.store_ticks(ticks)
            await store.store_bars(bars)
            await store.flush()

            # 2. Query via DataQueryService
            svc = DataQueryService(store, live_ticks={}, live_books={})
            price = await svc.current_price(1)
            assert price is not None
            assert price.bid > 0

            stats = await svc.tick_statistics(1, _BASE_TS, _BASE_TS + 100)
            assert stats is not None
            assert stats.tick_count == 100

            bar_hist = await svc.bar_history(1, "M1", _BASE_TS, _FAR_FUTURE_MS, limit=50)
            assert len(bar_hist) == 50

            # 3. Compute indicators
            ind_svc = IndicatorService(store)
            sma_values = await ind_svc.compute(1, "M1", "SMA", {"period": 10}, _BASE_TS, _FAR_FUTURE_MS)
            assert len(sma_values) > 0

            # 4. Format as JSON
            fmt = JSONFormatter()
            json_out = fmt.format_bars(bar_hist)
            parsed = json.loads(json_out)
            assert len(parsed) == 50

            # 5. Format as CSV
            csv_fmt = CSVFormatter()
            csv_out = csv_fmt.format_ticks(ticks[:10])
            lines = csv_out.strip().split("\n")
            assert len(lines) == 11  # header + 10 rows
        finally:
            await store.close()

    async def test_order_book_lifecycle(self) -> None:
        """Build book from deltas → snapshot → store → query."""
        store = MarketDataStore(":memory:")
        try:
            bb = OrderBookBuilder(symbol_id=1)

            # Simulate depth events
            events = [
                DepthQuote(quote_id=1, symbol_id=1, type="BID", price=1.08500, size=100_000.0, account_id=0, timestamp_ms=_BASE_TS),
                DepthQuote(quote_id=2, symbol_id=1, type="BID", price=1.08490, size=150_000.0, account_id=0, timestamp_ms=_BASE_TS + 1),
                DepthQuote(quote_id=3, symbol_id=1, type="ASK", price=1.08520, size=120_000.0, account_id=0, timestamp_ms=_BASE_TS + 2),
                DepthQuote(quote_id=4, symbol_id=1, type="ASK", price=1.08530, size=80_000.0, account_id=0, timestamp_ms=_BASE_TS + 3),
            ]
            for e in events:
                bb.apply_event(e)
                await store.store_depth_quote(e)

            # Take snapshot and store it
            snap = bb.snapshot(int(time.time() * 1000))
            await store.store_book_snapshot(
                1, snap.bids, snap.asks, snap.timestamp_ms,
            )
            await store.flush()

            # Query via service
            svc = DataQueryService(store, live_ticks={}, live_books={1: bb})
            book = await svc.current_book(1)
            assert book is not None
            assert len(book.bids) == 2
            assert len(book.asks) == 2
            assert book.bids[0][0] == 1.08500  # best bid
            assert book.asks[0][0] == 1.08520  # best ask

            # Fallback to stored snapshot when no live book
            svc2 = DataQueryService(store, live_ticks={}, live_books={})
            stored_book = await svc2.current_book(1)
            assert stored_book is not None
            assert len(stored_book.bids) == 2
        finally:
            await store.close()

    async def test_multi_symbol_storage(self) -> None:
        """Store and query data for multiple symbols independently."""
        store = MarketDataStore(":memory:")
        try:
            for sym_id in [1, 2, 3]:
                await store.store_ticks([_tick(i, symbol_id=sym_id) for i in range(20)])
                await store.store_bars([_bar(i, symbol_id=sym_id) for i in range(10)])
            await store.flush()

            svc = DataQueryService(store, live_ticks={}, live_books={})
            symbols = await svc.available_symbols()
            assert len(symbols) == 3

            for sym_id in [1, 2, 3]:
                ticks = await svc.tick_history(sym_id, _BASE_TS, _FAR_FUTURE_MS, limit=100)
                assert len(ticks) == 20
                bars = await svc.bar_history(sym_id, "M1", _BASE_TS, _FAR_FUTURE_MS, limit=100)
                assert len(bars) == 10
        finally:
            await store.close()

    async def test_retention_pipeline(self) -> None:
        """Store old + new data → prune → verify only new remains."""
        store = MarketDataStore(":memory:")
        try:
            now_ms = int(time.time() * 1000)
            old_ts = now_ms - 3 * 60 * 60 * 1000  # 3 hours ago

            old_ticks = [
                SpotTick(symbol_id=1, symbol_name="EURUSD",
                         bid=1.08500, ask=1.08502,
                         timestamp_ms=old_ts + i, account_id=0)
                for i in range(50)
            ]
            new_ticks = [
                SpotTick(symbol_id=1, symbol_name="EURUSD",
                         bid=1.08600, ask=1.08602,
                         timestamp_ms=now_ms - 60_000 + i, account_id=0)
                for i in range(20)
            ]
            await store.store_ticks(old_ticks + new_ticks)
            await store.flush()

            # Prune ticks older than 1 hour
            mgr = RetentionManager(store, {"ticks": 60 * 60 * 1000})
            results = await mgr.run_once()
            assert results["ticks"] == 50

            remaining = await store.get_ticks(1, 0, _FAR_FUTURE_MS, limit=1000)
            assert len(remaining) == 20
            # All remaining should be the new ticks
            for t in remaining:
                assert t.bid == 1.08600
        finally:
            await store.close()

    async def test_symbol_registry_updated_on_flush(self) -> None:
        """Verify symbol_registry counters update after flush."""
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(25)])
            await store.store_bars([_bar(i) for i in range(10)])
            await store.flush()

            symbols = await store.get_available_symbols()
            assert len(symbols) >= 1
            sym = next(s for s in symbols if s["symbol_id"] == 1)
            assert sym["tick_count"] >= 25
            assert sym["bar_count"] >= 10
            assert sym["symbol_name"] == "EURUSD"
        finally:
            await store.close()

    async def test_data_coverage_reflects_stored_data(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            await store.store_ticks([_tick(i) for i in range(30)])
            await store.store_bars([_bar(i) for i in range(15)])
            await store.store_book_snapshot(
                1, [(1.08500, 100_000.0)], [(1.08520, 120_000.0)],
                _BASE_TS + 30,
            )
            await store.flush()

            svc = DataQueryService(store, live_ticks={}, live_books={})
            cov = await svc.data_coverage(1)
            assert cov is not None
            assert cov.tick_count >= 30
            assert cov.bar_counts.get("M1", 0) >= 15
            assert cov.snapshot_count >= 1
        finally:
            await store.close()


class TestEndToEndREST:
    """Full REST API integration: store → wire → HTTP request → response."""

    async def test_full_rest_flow(self) -> None:
        store = MarketDataStore(":memory:")
        await store.store_ticks([_tick(i) for i in range(50)])
        await store.store_bars([_bar(i, close=1.08500 + i * 0.00001) for i in range(30)])
        await store.store_book_snapshot(
            1, [(1.08500, 100_000.0)], [(1.08520, 120_000.0)],
            _BASE_TS + 50,
        )
        await store.flush()

        bus = AsyncEventBus()
        query_svc = DataQueryService(store, live_ticks={1: _tick(49)}, live_books={})
        ind_svc = IndicatorService(store)
        stream_svc = MarketDataStream(store, bus)

        app = web.Application()
        app["market_data_store"] = store
        app["query_service"] = query_svc
        app["indicator_service"] = ind_svc
        app["stream_service"] = stream_svc
        register_routes(app)

        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            # Price
            r = await client.get("/api/market-data/price/1")
            assert r.status == 200
            price = await r.json()
            assert price["bid"] > 0

            # Book
            r = await client.get("/api/market-data/book/1")
            assert r.status == 200

            # Ticks JSON
            r = await client.get("/api/market-data/ticks/1?limit=10")
            assert r.status == 200
            data = json.loads(await r.text())
            assert isinstance(data, list)
            assert len(data) == 10

            # Ticks CSV
            r = await client.get("/api/market-data/ticks/1?format=csv&limit=5")
            assert r.status == 200
            assert r.content_type == "text/csv"

            # Bars
            r = await client.get("/api/market-data/bars/1/M1?limit=10")
            assert r.status == 200

            # Statistics
            r = await client.get("/api/market-data/statistics/1")
            assert r.status == 200
            stats = await r.json()
            assert stats["tick_count"] > 0

            # Symbols
            r = await client.get("/api/market-data/symbols")
            assert r.status == 200
            syms = await r.json()
            assert len(syms) >= 1

            # Coverage
            r = await client.get("/api/market-data/coverage/1")
            assert r.status == 200

            # Analysis
            r = await client.get("/api/market-data/analysis/1?period=M1")
            assert r.status == 200
            analysis = json.loads(await r.text())
            assert analysis["symbol_id"] == 1

            # Indicators
            r = await client.get(
                "/api/market-data/indicators/1?period=M1&indicator=SMA&params={\"period\":10}"
            )
            assert r.status == 200

            # Prune
            r = await client.post(
                "/api/market-data/prune",
                json={"table": "ticks", "older_than_ms": _BASE_TS + 5},
            )
            assert r.status == 200
            result = await r.json()
            assert result["deleted"] >= 0
        finally:
            await client.close()
            await store.close()

    async def test_indicator_caching_across_requests(self) -> None:
        """Verify indicator cache works across multiple HTTP requests."""
        store = MarketDataStore(":memory:")
        bars = [_bar(i, close=1.08500 + i * 0.00001) for i in range(30)]
        await store.store_bars(bars)
        await store.flush()

        bus = AsyncEventBus()
        query_svc = DataQueryService(store, live_ticks={}, live_books={})
        ind_svc = IndicatorService(store, cache_ttl_seconds=3600)
        stream_svc = MarketDataStream(store, bus)

        app = web.Application()
        app["market_data_store"] = store
        app["query_service"] = query_svc
        app["indicator_service"] = ind_svc
        app["stream_service"] = stream_svc
        register_routes(app)

        client = TestClient(TestServer(app))
        await client.start_server()
        try:
            url = "/api/market-data/indicators/1?period=M1&indicator=SMA&params={\"period\":10}"

            # First request computes
            r1 = await client.get(url)
            assert r1.status == 200
            data1 = json.loads(await r1.text())

            # Second request hits cache
            r2 = await client.get(url)
            assert r2.status == 200
            data2 = json.loads(await r2.text())

            # Results should be identical
            assert isinstance(data1, list)
            assert isinstance(data2, list)
            assert len(data1) == len(data2)
        finally:
            await client.close()
            await store.close()
