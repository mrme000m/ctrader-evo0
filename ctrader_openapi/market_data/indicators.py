"""IndicatorService — cached indicator computation over stored bars."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

from ctrader_openapi.client.indicators import (
    ATR,
    EMA,
    MACD,
    RSI,
    SMA,
    Momentum,
    Stochastic,
)
from ctrader_openapi.client.series import OHLCVSeries
from ctrader_openapi.market_data.models import IndicatorValue
from ctrader_openapi.market_data.store import MarketDataStore

_INDICATOR_REGISTRY: dict[str, type] = {
    "SMA": SMA,
    "EMA": EMA,
    "RSI": RSI,
    "ATR": ATR,
    "Momentum": Momentum,
    "Stochastic": Stochastic,
    "MACD": MACD,
}


def _canonical_params(params: dict[str, Any]) -> str:
    return json.dumps(params, sort_keys=True, separators=(",", ":"))


def _params_hash(params: dict[str, Any]) -> str:
    return hashlib.sha256(_canonical_params(params).encode()).hexdigest()[:16]


class IndicatorService:
    """Compute and cache technical indicators over historical data."""

    def __init__(self, store: MarketDataStore, cache_ttl_seconds: int = 60) -> None:
        self.store = store
        self.cache_ttl = cache_ttl_seconds

    async def compute(
        self,
        symbol_id: int,
        period: str,
        indicator: str,
        params: dict[str, Any] | None = None,
        from_ms: int = 0,
        to_ms: int = 0,
        use_cache: bool = True,
    ) -> list[IndicatorValue]:
        params = params or {}
        indicator_cls = _INDICATOR_REGISTRY.get(indicator)
        if indicator_cls is None:
            raise ValueError(f"Unknown indicator: {indicator}")

        # Check cache BEFORE loading bars from storage
        if use_cache:
            cached = await self._find_cached(symbol_id, period, indicator, params, from_ms, to_ms)
            if cached:
                return cached

        bars = await self.store.get_bars(symbol_id, period, from_ms, to_ms, limit=1_000_000)
        if not bars:
            return []

        series = OHLCVSeries(capacity=len(bars))
        for b in bars:
            series.push(b.open, b.high, b.low, b.close, b.volume, b.timestamp_ms)

        indic = indicator_cls(**params)
        values = indic.compute(series)
        results: list[IndicatorValue] = []
        timestamps = [b.timestamp_ms for b in bars]
        if values is not None:
            if isinstance(values, (int, float)):
                results.append(
                    IndicatorValue(
                        symbol_id=symbol_id,
                        period=period,
                        indicator=indicator,
                        params=params,
                        timestamp_ms=timestamps[-1],
                        value=float(values),
                    )
                )
            elif hasattr(values, "__iter__"):
                for ts, val in zip(timestamps, values, strict=False):
                    if val is not None:
                        results.append(
                            IndicatorValue(
                                symbol_id=symbol_id,
                                period=period,
                                indicator=indicator,
                                params=params,
                                timestamp_ms=ts,
                                value=float(val) if val is not None else None,
                            )
                        )

        if results and use_cache:
            await self._cache_results(symbol_id, period, indicator, params, results)
        return results

    async def compute_latest(
        self, symbol_id: int, period: str, indicator: str, params: dict[str, Any] | None = None
    ) -> IndicatorValue | None:
        params = params or {}
        now = int(time.time() * 1000)
        vals = await self.compute(symbol_id, period, indicator, params, from_ms=0, to_ms=now)
        return vals[-1] if vals else None

    async def compute_multi(
        self,
        symbol_id: int,
        period: str,
        indicators: list[tuple[str, dict[str, Any]]],
        from_ms: int = 0,
        to_ms: int = 0,
    ) -> dict[str, list[IndicatorValue]]:
        results: dict[str, list[IndicatorValue]] = {}
        for name, params in indicators:
            results[name] = await self.compute(
                symbol_id, period, name, params, from_ms, to_ms
            )
        return results

    async def invalidate_cache(self, symbol_id: int, period: str | None = None) -> int:
        return await self.store.delete_indicator_cache(symbol_id, period)

    async def _find_cached(
        self, symbol_id: int, period: str, indicator: str, params: dict[str, Any], from_ms: int, to_ms: int
    ) -> list[IndicatorValue] | None:
        ph = _params_hash(params)
        cutoff = time.time() - self.cache_ttl
        rows = await self.store.get_indicator_cache(
            symbol_id, period, indicator, ph, from_ms, to_ms, cutoff
        )
        if not rows:
            return None
        return [
            IndicatorValue(
                symbol_id=symbol_id,
                period=period,
                indicator=indicator,
                params=params,
                timestamp_ms=r["timestamp_ms"],
                value=r["value"],
                values=json.loads(r["value_json"]) if r["value_json"] else None,
            )
            for r in rows
        ]

    async def _cache_results(
        self,
        symbol_id: int,
        period: str,
        indicator: str,
        params: dict[str, Any],
        results: list[IndicatorValue],
    ) -> None:
        if not results:
            return
        ph = _params_hash(params)
        params_json = _canonical_params(params)
        now = time.time()
        rows = [
            (
                symbol_id,
                period,
                indicator,
                params_json,
                ph,
                r.timestamp_ms,
                r.value,
                json.dumps(r.values, sort_keys=True) if r.values else None,
                now,
            )
            for r in results
        ]
        await self.store.put_indicator_cache(
            symbol_id, period, indicator, params_json, ph, rows
        )
