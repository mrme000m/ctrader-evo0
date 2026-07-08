"""Tests for market data REST routes — aiohttp test client against in-memory store."""

from __future__ import annotations

import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.routes import register_routes
from ctrader_openapi.market_data.store import MarketDataStore
from ctrader_openapi.market_data.stream import MarketDataStream

_BASE_TS = 1_700_000_000_000


def _tick(i: int) -> SpotTick:
    return SpotTick(
        symbol_id=1, symbol_name="EURUSD",
        bid=1.08500 + i * 0.00001, ask=1.08502 + i * 0.00001,
        timestamp_ms=_BASE_TS + i, account_id=0,
    )


def _bar(i: int) -> Bar:
    return Bar(
        symbol_id=1, symbol_name="EURUSD", period="M1",
        open=1.08500, high=1.08560, low=1.08490, close=1.08540 + i * 0.00001,
        volume=float(i + 1), timestamp_ms=_BASE_TS + i * 60_000, account_id=0,
    )


async def _make_client():
    """Build app + client, return (client, store) for cleanup."""
    store = MarketDataStore(":memory:")
    await store.store_ticks([_tick(i) for i in range(30)])
    await store.store_bars([_bar(i) for i in range(30)])
    await store.store_book_snapshot(
        1, [(1.08500, 100_000.0), (1.08490, 150_000.0)],
        [(1.08520, 120_000.0), (1.08530, 80_000.0)],
        _BASE_TS + 30, account_id=0,
    )
    await store.flush()

    bus = AsyncEventBus()
    bb = OrderBookBuilder(symbol_id=1)
    bb.apply_event(DepthQuote(quote_id=1, symbol_id=1, type="BID", price=1.08500, size=100_000.0, account_id=0, timestamp_ms=_BASE_TS))
    bb.apply_event(DepthQuote(quote_id=2, symbol_id=1, type="ASK", price=1.08520, size=120_000.0, account_id=0, timestamp_ms=_BASE_TS))

    query_service = DataQueryService(
        store=store,
        live_ticks={1: _tick(29)},
        live_books={1: bb},
    )
    indicator_service = IndicatorService(store)
    stream_service = MarketDataStream(store, bus)

    app = web.Application()
    app["market_data_store"] = store
    app["query_service"] = query_service
    app["indicator_service"] = indicator_service
    app["stream_service"] = stream_service
    register_routes(app)

    client = TestClient(TestServer(app))
    await client.start_server()
    return client, store


class TestMarketDataRoutes:
    async def test_price_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/price/1")
            assert resp.status == 200
            data = await resp.json()
            assert data["symbol_id"] == 1
            assert data["bid"] > 0
            assert data["ask"] >= data["bid"]
            assert "spread" in data
            assert "mid" in data
        finally:
            await client.close()
            await store.close()

    async def test_price_not_found(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/price/999")
            assert resp.status == 404
        finally:
            await client.close()
            await store.close()

    async def test_book_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/book/1")
            assert resp.status == 200
            text = await resp.text()
            data = json.loads(text)
            assert "bids" in data
            assert "asks" in data
        finally:
            await client.close()
            await store.close()

    async def test_book_not_found(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/book/999")
            assert resp.status == 404
        finally:
            await client.close()
            await store.close()

    async def test_bar_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/bar/1/M1")
            assert resp.status == 200
            data = await resp.json()
            assert data["symbol_id"] == 1
            assert data["period"] == "M1"
            assert "open" in data
            assert "close" in data
        finally:
            await client.close()
            await store.close()

    async def test_ticks_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/ticks/1?limit=10")
            assert resp.status == 200
            text = await resp.text()
            data = json.loads(text)
            assert isinstance(data, list)
            assert len(data) == 10
        finally:
            await client.close()
            await store.close()

    async def test_ticks_csv_format(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/ticks/1?format=csv&limit=5")
            assert resp.status == 200
            assert resp.content_type == "text/csv"
            text = await resp.text()
            lines = text.strip().split("\n")
            assert len(lines) == 6
        finally:
            await client.close()
            await store.close()

    async def test_bars_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/bars/1/M1?limit=5")
            assert resp.status == 200
            text = await resp.text()
            data = json.loads(text)
            assert isinstance(data, list)
            assert len(data) == 5
        finally:
            await client.close()
            await store.close()

    async def test_statistics_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/statistics/1")
            assert resp.status == 200
            data = await resp.json()
            assert data["tick_count"] > 0
            assert "vwap" in data
            assert "spread_mean" in data
        finally:
            await client.close()
            await store.close()

    async def test_statistics_not_found(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/statistics/999")
            assert resp.status == 404
        finally:
            await client.close()
            await store.close()

    async def test_symbols_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/symbols")
            assert resp.status == 200
            data = await resp.json()
            assert isinstance(data, list)
            assert len(data) >= 1
            assert data[0]["symbol_id"] == 1
        finally:
            await client.close()
            await store.close()

    async def test_coverage_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/coverage/1")
            assert resp.status == 200
            data = await resp.json()
            assert data["symbol_id"] == 1
            assert data["tick_count"] >= 30
        finally:
            await client.close()
            await store.close()

    async def test_indicators_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get(
                "/api/market-data/indicators/1?period=M1&indicator=SMA&params={\"period\":10}"
            )
            assert resp.status == 200
            text = await resp.text()
            data = json.loads(text)
            assert isinstance(data, list)
        finally:
            await client.close()
            await store.close()

    async def test_analysis_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/analysis/1?period=M1")
            assert resp.status == 200
            text = await resp.text()
            data = json.loads(text)
            assert data["symbol_id"] == 1
            assert "current_price" in data
            assert "price_change" in data
        finally:
            await client.close()
            await store.close()

    async def test_analysis_not_found(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/analysis/999?period=M1")
            assert resp.status == 404
        finally:
            await client.close()
            await store.close()

    async def test_prune_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.post(
                "/api/market-data/prune",
                json={"table": "ticks", "older_than_ms": _BASE_TS + 10},
            )
            assert resp.status == 200
            data = await resp.json()
            assert data["table"] == "ticks"
            assert data["deleted"] >= 0
        finally:
            await client.close()
            await store.close()

    async def test_prune_missing_params(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.post("/api/market-data/prune", json={})
            assert resp.status == 400
        finally:
            await client.close()
            await store.close()

    async def test_depth_endpoint(self) -> None:
        client, store = await _make_client()
        try:
            resp = await client.get("/api/market-data/depth/1")
            assert resp.status == 200
            data = await resp.json()
            assert isinstance(data, list)
        finally:
            await client.close()
            await store.close()
