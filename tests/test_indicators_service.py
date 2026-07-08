"""Tests for IndicatorService — cached indicator computation over stored bars."""

from __future__ import annotations

from ctrader_openapi.common.models import Bar
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.store import MarketDataStore

_BASE_TS = 1_700_000_000_000
_FAR_FUTURE_MS = 9_999_999_999_999


def _bar(i: int, close: float = 1.08540) -> Bar:
    return Bar(
        symbol_id=1, symbol_name="EURUSD", period="M1",
        open=close - 0.00010, high=close + 0.00020, low=close - 0.00020,
        close=close, volume=float(i + 1),
        timestamp_ms=_BASE_TS + i * 60_000, account_id=0,
    )


def _make_bars(n: int, start_price: float = 1.08500) -> list[Bar]:
    """Generate n bars with a gentle uptrend for indicator testing."""
    bars = []
    price = start_price
    for i in range(n):
        price += 0.00001 * ((i % 3) - 1)  # slight oscillation
        bars.append(_bar(i, close=price))
    return bars


class TestIndicatorService:
    async def test_sma_computation(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            values = await svc.compute(1, "M1", "SMA", {"period": 10}, _BASE_TS, _FAR_FUTURE_MS)
            assert len(values) > 0
            # SMA is a scalar indicator — it returns the latest computed value
            assert len(values) == 1
            for v in values:
                assert v.value is not None
                assert v.indicator == "SMA"
                assert v.period == "M1"
        finally:
            await store.close()

    async def test_ema_computation(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            values = await svc.compute(1, "M1", "EMA", {"period": 10}, _BASE_TS, _FAR_FUTURE_MS)
            assert len(values) > 0
            for v in values:
                assert v.value is not None
        finally:
            await store.close()

    async def test_rsi_computation(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            values = await svc.compute(1, "M1", "RSI", {"period": 14}, _BASE_TS, _FAR_FUTURE_MS)
            assert len(values) > 0
            for v in values:
                assert v.value is not None
                assert 0 <= v.value <= 100  # RSI is bounded [0, 100]
        finally:
            await store.close()

    async def test_compute_latest(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            latest = await svc.compute_latest(1, "M1", "SMA", {"period": 10})
            assert latest is not None
            assert latest.value is not None
            assert latest.timestamp_ms == _BASE_TS + 29 * 60_000
        finally:
            await store.close()

    async def test_compute_latest_returns_none_for_insufficient_data(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(5)  # Not enough for SMA(10)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            latest = await svc.compute_latest(1, "M1", "SMA", {"period": 10})
            assert latest is None
        finally:
            await store.close()

    async def test_compute_multi(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            results = await svc.compute_multi(
                1, "M1",
                [("SMA", {"period": 10}), ("EMA", {"period": 10})],
                _BASE_TS, _FAR_FUTURE_MS,
            )
            assert "SMA" in results
            assert "EMA" in results
            assert len(results["SMA"]) > 0
            assert len(results["EMA"]) > 0
        finally:
            await store.close()

    async def test_cache_hit_avoids_recomputation(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store, cache_ttl_seconds=3600)
            # First call computes and caches
            values1 = await svc.compute(1, "M1", "SMA", {"period": 10}, _BASE_TS, _FAR_FUTURE_MS)
            # Second call should hit cache
            values2 = await svc.compute(1, "M1", "SMA", {"period": 10}, _BASE_TS, _FAR_FUTURE_MS)
            assert len(values1) == len(values2)
            for v1, v2 in zip(values1, values2):
                assert v1.value == v2.value
        finally:
            await store.close()

    async def test_invalidate_cache(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store, cache_ttl_seconds=3600)
            await svc.compute(1, "M1", "SMA", {"period": 10}, _BASE_TS, _FAR_FUTURE_MS)
            deleted = await svc.invalidate_cache(1, "M1")
            assert deleted > 0
        finally:
            await store.close()

    async def test_unknown_indicator_raises(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            bars = _make_bars(30)
            await store.store_bars(bars)
            await store.flush()

            svc = IndicatorService(store)
            try:
                await svc.compute(1, "M1", "NONEXISTENT", {}, _BASE_TS, _FAR_FUTURE_MS)
                raise AssertionError("Expected ValueError")
            except (ValueError, KeyError):
                pass
        finally:
            await store.close()

    async def test_empty_store_returns_empty(self) -> None:
        store = MarketDataStore(":memory:")
        try:
            svc = IndicatorService(store)
            values = await svc.compute(999, "M1", "SMA", {"period": 10}, 0, _FAR_FUTURE_MS)
            assert values == []
        finally:
            await store.close()
