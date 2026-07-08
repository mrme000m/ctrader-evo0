"""Integration test: stream live ticks from cTrader demo and store them.

Uses tokens.json for OAuth authentication. Connects to demo.ctraderapi.com,
subscribes to spot prices, receives live ticks via the AsyncEventBus,
persists them through MarketDataStore, and reads them back to verify
end-to-end flow.
"""

from __future__ import annotations

import asyncio
import tempfile
import time
from pathlib import Path

import pytest

from ctrader_openapi.market_data.store import MarketDataStore

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

_SPOT_WAIT_TIMEOUT = 15.0


class TestMarketDataStoreStreaming:
    async def test_stream_and_store_live_ticks(self, session, demo_account_id):
        """Receive live ticks, persist them, read them back."""
        store = MarketDataStore(":memory:")
        # Wire the store into the manager so _persist() buffers ticks.
        old_store = session.market_data._tick_store
        try:
            session.market_data._tick_store = store

            await session.market_data.load_symbols(demo_account_id)
            target_id = 1
            if target_id not in session.market_data._symbols:
                target_id = next(iter(session.market_data._symbols), None)
            if target_id is None:
                pytest.skip("No symbols available")

            await session.market_data.subscribe_spots(demo_account_id, [target_id])

            # Wait for ticks to arrive and be persisted.
            ticks_received = 0
            for _ in range(int(_SPOT_WAIT_TIMEOUT / 0.2)):
                tick = session.market_data.get_last_tick(target_id)
                if tick is not None:
                    ticks_received += 1
                if ticks_received >= 3:
                    break
                await asyncio.sleep(0.2)

            # Flush the background buffer so ticks land in SQLite.
            await store.flush()

            # Read back everything we received.
            stored = await store.get_ticks(
                target_id, 0, 9_999_999_999_999, limit=10_000
            )
            assert len(stored) >= 1, (
                f"Expected ≥1 stored tick, got {len(stored)}. "
                f"Live ticks seen: {ticks_received}"
            )
            for t in stored:
                assert t.symbol_id == target_id
                assert t.bid > 0
                assert t.ask >= t.bid
            print(f"Stored {len(stored)} ticks for symbol {target_id}")
        finally:
            session.market_data._tick_store = old_store
            await store.close()

    async def test_stream_and_store_to_disk(self, session, demo_account_id):
        """Same as above but using a real temp-file database."""
        with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as f:
            db_path = f.name

        store = MarketDataStore(db_path)
        old_store = session.market_data._tick_store
        try:
            session.market_data._tick_store = store

            await session.market_data.load_symbols(demo_account_id)
            target_id = 1
            if target_id not in session.market_data._symbols:
                target_id = next(iter(session.market_data._symbols), None)
            if target_id is None:
                pytest.skip("No symbols available")

            await session.market_data.subscribe_spots(demo_account_id, [target_id])

            for _ in range(int(_SPOT_WAIT_TIMEOUT / 0.2)):
                if session.market_data.get_last_tick(target_id) is not None:
                    break
                await asyncio.sleep(0.2)

            # Allow the async handler task to finish _persist() before flushing.
            await asyncio.sleep(0.3)

            await store.flush()

            stored = await store.get_ticks(
                target_id, 0, 9_999_999_999_999, limit=1_000
            )
            assert len(stored) >= 1
        finally:
            session.market_data._tick_store = old_store
            await store.close()
            Path(db_path).unlink(missing_ok=True)

    async def test_store_historical_bars(self, session, demo_account_id):
        """Fetch bars from cTrader and store them in MarketDataStore."""
        store = MarketDataStore(":memory:")
        try:
            now_ms = int(time.time() * 1000)
            from_ts = now_ms - 24 * 60 * 60 * 1000
            bars = await session.market_data.get_historical_bars(
                demo_account_id, 1, "M1", from_ts, now_ms, count=10
            )
            if not bars:
                pytest.skip("No historical bars returned")

            await store.store_bars(bars)
            await store.flush()

            stored = await store.get_bars(
                1, "M1", 0, 9_999_999_999_999, limit=1_000
            )
            assert len(stored) == len(bars)
            for s, b in zip(stored, bars, strict=True):
                assert s.symbol_id == b.symbol_id
                assert s.timestamp_ms == b.timestamp_ms
                assert s.close == b.close
            print(f"Stored {len(stored)} historical bars")
        finally:
            await store.close()
