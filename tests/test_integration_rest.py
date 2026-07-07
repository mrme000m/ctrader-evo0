"""Integration tests for the built-in REST server endpoints.

Starts the aiohttp server on a random free port and makes real HTTP requests.
"""

from __future__ import annotations

import asyncio
import time

import aiohttp
import pytest

from ctrader_openapi.server.app import create_app

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


@pytest.fixture
async def rest_server():
    """Start the built-in server on a random port."""
    from aiohttp import web

    app = create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    url = f"http://127.0.0.1:{port}"
    yield url
    await runner.cleanup()


class TestRestHealth:
    async def test_health_endpoint(self, rest_server):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{rest_server}/health") as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "status" in body or "connected" in body

    async def test_metrics_endpoint(self, rest_server):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{rest_server}/metrics") as resp:
                assert resp.status == 200

    async def test_index_endpoint(self, rest_server):
        async with aiohttp.ClientSession() as session:
            async with session.get(rest_server) as resp:
                assert resp.status == 200
                text = await resp.text()
                assert "cTrader" in text or "Dashboard" in text or "html" in text


class TestRestAccounts:
    async def test_api_status(self, rest_server):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{rest_server}/api/status") as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "saved_accounts" in body

    async def test_api_accounts_saved(self, rest_server):
        async with aiohttp.ClientSession() as session:
            async with session.get(f"{rest_server}/api/accounts-saved") as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "accounts" in body


class TestRestConnectAll:
    async def test_connect_all(self, rest_server):
        async with aiohttp.ClientSession() as session:
            async with session.post(f"{rest_server}/api/connect-all") as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "demo_connected" in body
                assert "live_connected" in body


class TestRestQueries:
    async def test_expected_margin_endpoint(self, rest_server, demo_account_id):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/expected-margin",
                json={
                    "account_id": demo_account_id,
                    "symbol_id": 1,
                    "volume_lots": 0.01,
                    "is_live": False,
                },
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "margin" in body

    async def test_unrealized_pnl_endpoint(self, rest_server, demo_account_id):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/unrealized-pnl",
                json={"account_id": demo_account_id, "is_live": False},
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "positionUnrealizedPnL" in body

    async def test_margin_calls_endpoint(self, rest_server, demo_account_id):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/margin-calls",
                json={"account_id": demo_account_id, "is_live": False},
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "margin_calls" in body

    async def test_cash_flow_endpoint(self, rest_server, demo_account_id):
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 7 * 24 * 60 * 60 * 1000
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/cash-flow",
                json={
                    "account_id": demo_account_id,
                    "from_timestamp": from_ts,
                    "to_timestamp": now_ms,
                    "is_live": False,
                },
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "deposit_withdraw" in body

    async def test_assets_endpoint(self, rest_server, demo_account_id):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/assets",
                json={"account_id": demo_account_id, "is_live": False},
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "assets" in body

    async def test_symbol_categories_endpoint(self, rest_server, demo_account_id):
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/symbol-categories",
                json={"account_id": demo_account_id, "is_live": False},
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "categories" in body

    async def test_historical_bars_endpoint(self, rest_server, demo_account_id):
        now_ms = int(asyncio.get_event_loop().time() * 1000)
        from_ts = now_ms - 24 * 60 * 60 * 1000
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/historical-bars",
                json={
                    "account_id": demo_account_id,
                    "symbol_id": 1,
                    "period": "M1",
                    "from_timestamp": from_ts,
                    "to_timestamp": now_ms,
                    "count": 5,
                    "is_live": False,
                },
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "bars" in body

    async def test_historical_ticks_endpoint(self, rest_server, demo_account_id):
        now_ms = int(asyncio.get_event_loop().time() * 1000)
        from_ts = now_ms - 60 * 60 * 1000
        async with aiohttp.ClientSession() as session:
            async with session.post(
                f"{rest_server}/api/historical-ticks",
                json={
                    "account_id": demo_account_id,
                    "symbol_id": 1,
                    "from_timestamp": from_ts,
                    "to_timestamp": now_ms,
                    "quote_type": 1,
                    "is_live": False,
                },
            ) as resp:
                assert resp.status == 200
                body = await resp.json()
                assert "ticks" in body
