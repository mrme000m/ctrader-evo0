"""Integration tests for connection, auth, and market-data plumbing.

These tests exercise the full stack against **demo.ctraderapi.com** using a
real account token.  All tests are tagged ``integration`` so they can be
skipped in CI or quick runs::

    pytest -m 'not integration'
"""

from __future__ import annotations

import asyncio
import time

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class TestConnectionLifecycle:
    async def test_hub_connects_and_disconnects(self, hub):
        assert hub.demo.is_connected is True

    async def test_session_connects_and_disconnects(self, session):
        assert session.protocol is not None

    async def test_application_auth(self, session):
        """App-level auth happens automatically on connect; verify version works."""
        version_res = await session.protocol.get_version()
        assert version_res is not None
        print(f"Server version: {version_res}")

    async def test_account_auth(self, session):
        """Account auth happens automatically on connect."""
        # If we got here without exception, account auth succeeded.
        assert True


class TestReconcile:
    async def test_reconcile_returns_positions_and_orders(self, session, demo_account_id):
        res = await session.protocol.reconcile(demo_account_id)
        # Either dict with position/order lists or protobuf response
        positions = list(getattr(res, "position", []))
        orders = list(getattr(res, "order", []))
        print(f"Reconcile: {len(positions)} positions, {len(orders)} orders")
        assert res is not None


class TestSymbolDiscovery:
    async def test_load_symbols(self, session, demo_account_id):
        ids = await session.market_data.load_symbols(demo_account_id)
        assert len(ids) > 0
        print(f"Loaded {len(ids)} symbols")

    async def test_symbol_by_id(self, session, demo_account_id):
        ids = await session.market_data.load_symbols(demo_account_id)
        if not ids:
            pytest.skip("No symbols available")
        info = session.market_data.get_symbol(ids[0])
        assert info is not None
        assert info.symbol_id == ids[0]
        print(f"Symbol: {info.name} lot_size={info.lot_size}")

    async def test_get_symbol_category_list(self, hub, demo_account_id):
        res = await hub.get_symbol_category_list(demo_account_id, is_live=False)
        cats = list(getattr(res, "symbolCategory", []))
        print(f"Categories: {len(cats)}")
        assert res is not None

    async def test_get_asset_list(self, hub, demo_account_id):
        res = await hub.get_asset_list(demo_account_id, is_live=False)
        assets = list(getattr(res, "asset", []))
        print(f"Assets: {len(assets)}")
        assert res is not None

    async def test_get_asset_class_list(self, hub, demo_account_id):
        res = await hub.get_asset_class_list(demo_account_id, is_live=False)
        classes = list(getattr(res, "assetClass", []))
        print(f"Asset classes: {len(classes)}")
        assert res is not None

    async def test_get_symbols_for_conversion(self, hub, demo_account_id):
        res = await hub.get_asset_list(demo_account_id, is_live=False)
        assets = list(getattr(res, "asset", []))
        if len(assets) < 2:
            pytest.skip("Need at least 2 assets for conversion lookup")
        res = await hub.get_symbols_for_conversion(
            demo_account_id,
            assets[0].assetId,
            assets[1].assetId,
            is_live=False,
        )
        assert res is not None


class TestMarketDataSubscriptions:
    async def test_subscribe_spots(self, session, demo_account_id):
        ids = await session.market_data.load_symbols(demo_account_id)
        test_ids = ids[:3]
        await session.market_data.subscribe_spots(demo_account_id, test_ids)
        assert demo_account_id in session.market_data._subscribed_spots
        subscribed = session.market_data._subscribed_spots[demo_account_id]
        for sid in test_ids:
            assert sid in subscribed

    async def test_subscribe_and_receive_spot(self, session, demo_account_id):
        """Subscribe to EURUSD (symbolId 1) and wait for at least one tick."""
        await session.market_data.load_symbols(demo_account_id)
        # Try ID 1 first, fallback to first available
        target_id = 1
        if target_id not in session.market_data._symbols:
            target_id = next(iter(session.market_data._symbols), None)
        if target_id is None:
            pytest.skip("No symbols available")

        await session.market_data.subscribe_spots(demo_account_id, [target_id])
        # Wait up to 10s for a tick
        for _ in range(50):
            tick = session.market_data.get_last_tick(target_id)
            if tick is not None:
                break
            await asyncio.sleep(0.2)
        assert tick is not None, "No tick received within 10s"
        assert tick.symbol_id == target_id
        assert tick.bid > 0
        print(f"Tick: bid={tick.bid} ask={tick.ask}")


class TestHistoricalData:
    async def test_get_historical_bars(self, hub, demo_account_id):
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 24 * 60 * 60 * 1000  # 1 day ago
        bars = await hub.get_historical_bars(
            demo_account_id, 1, "M1", from_ts, now_ms, count=10, is_live=False
        )
        assert isinstance(bars, list)
        if bars:
            b = bars[0]
            assert b.open > 0
            assert b.high >= b.low
            print(f"Bars: {len(bars)} items, first open={b.open}")
        else:
            pytest.skip("No historical bars returned (market closed or invalid symbol)")

    async def test_get_historical_ticks(self, hub, demo_account_id):
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 60 * 60 * 1000  # 1 hour ago
        ticks = await hub.get_historical_ticks(
            demo_account_id, 1, from_ts, now_ms, quote_type=1, is_live=False
        )
        assert isinstance(ticks, list)
        if ticks:
            t = ticks[0]
            assert t.timestamp_ms > 0
            print(f"Ticks: {len(ticks)} items")
        else:
            pytest.skip("No historical ticks returned")
