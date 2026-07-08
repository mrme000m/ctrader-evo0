"""REST routes for the Market Data layer."""

from __future__ import annotations

from typing import Any

from aiohttp import web

from ctrader_openapi.market_data.formatters import CSVFormatter, JSONFormatter
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.models import AnalysisReport
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.stream import MarketDataStream


class _HandlerBase:
    def __init__(self, app: web.Application) -> None:
        self.app = app
        self.query: DataQueryService = app["query_service"]
        self.indicators: IndicatorService = app["indicator_service"]
        self.stream: MarketDataStream = app["stream_service"]

    def _formatter(self, request: web.Request) -> JSONFormatter | CSVFormatter:
        fmt = request.query.get("format", "json")
        return CSVFormatter() if fmt == "csv" else JSONFormatter()

    def _formatted_response(self, data: str, formatter: JSONFormatter | CSVFormatter) -> web.Response:
        if isinstance(formatter, CSVFormatter):
            return web.Response(text=data, content_type="text/csv")
        return web.Response(text=data, content_type="application/json")


class PriceHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        price = await self.query.current_price(symbol_id)
        if price is None:
            raise web.HTTPNotFound()
        return web.json_response(
            {
                "symbol_id": price.symbol_id,
                "symbol_name": price.symbol_name,
                "bid": price.bid,
                "ask": price.ask,
                "spread": price.spread,
                "mid": price.mid,
                "timestamp_ms": price.timestamp_ms,
            }
        )


class BookHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        book = await self.query.current_book(symbol_id)
        if book is None:
            raise web.HTTPNotFound()
        fmt = self._formatter(request)
        return web.Response(
            body=fmt.format_book(book),
            content_type=fmt.content_type,
        )


class BarHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        period = request.match_info["period"]
        bar = await self.query.current_bar(symbol_id, period)
        if bar is None:
            raise web.HTTPNotFound()
        return web.json_response(
            {
                "symbol_id": bar.symbol_id,
                "period": bar.period,
                "timestamp_ms": bar.timestamp_ms,
                "open": bar.open,
                "high": bar.high,
                "low": bar.low,
                "close": bar.close,
                "volume": bar.volume,
            }
        )


class TicksHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        from_ms = int(request.query.get("from", 0))
        to_ms = int(request.query.get("to", 9_999_999_999_999))
        limit = min(int(request.query.get("limit", 1000)), 50000)
        ticks = await self.query.tick_history(symbol_id, from_ms, to_ms, limit)
        fmt = self._formatter(request)
        return web.Response(
            body=fmt.format_ticks(ticks),
            content_type=fmt.content_type,
        )


class BarsHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        period = request.match_info["period"]
        from_ms = int(request.query.get("from", 0))
        to_ms = int(request.query.get("to", 9_999_999_999_999))
        limit = min(int(request.query.get("limit", 1000)), 50000)
        bars = await self.query.bar_history(symbol_id, period, from_ms, to_ms, limit)
        fmt = self._formatter(request)
        return web.Response(
            body=fmt.format_bars(bars),
            content_type=fmt.content_type,
        )


class DepthHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        from_ms = int(request.query.get("from", 0))
        to_ms = int(request.query.get("to", 9_999_999_999_999))
        limit = min(int(request.query.get("limit", 1000)), 50000)
        depth = await self.query.depth_history(symbol_id, from_ms, to_ms, limit)
        return web.json_response([{"symbol_id": d.symbol_id, "quote_id": d.quote_id, "type": d.type, "price": d.price, "size": d.size} for d in depth])


class AnalysisHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        period = request.query.get("period", "M1")
        from_ms = int(request.query.get("from", 0))
        to_ms = int(request.query.get("to", 9_999_999_999_999))
        bars = await self.query.bar_history(symbol_id, period, from_ms, to_ms, limit=10000)
        if not bars:
            raise web.HTTPNotFound()
        prices = [b.close for b in bars]
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        volumes = [b.volume for b in bars]
        current = prices[-1]
        p_open = prices[0]
        change = current - p_open
        change_pct = (change / p_open) * 100 if p_open else 0.0
        # Indicator examples
        indicators: dict[str, list[Any]] = {}
        try:
            sma20 = await self.indicators.compute(symbol_id, period, "SMA", {"period": 20}, from_ms, to_ms)
            if sma20:
                indicators["SMA20"] = [{"ts": v.timestamp_ms, "value": v.value} for v in sma20]
        except Exception:
            pass
        try:
            rsi14 = await self.indicators.compute(symbol_id, period, "RSI", {"period": 14}, from_ms, to_ms)
            if rsi14:
                indicators["RSI14"] = [{"ts": v.timestamp_ms, "value": v.value} for v in rsi14]
        except Exception:
            pass
        report = AnalysisReport(
            symbol_id=symbol_id,
            symbol_name=bars[-1].symbol_name,
            period=period,
            from_ms=from_ms,
            to_ms=to_ms,
            current_price=current,
            price_change=change,
            price_change_pct=change_pct,
            period_high=max(highs) if highs else current,
            period_low=min(lows) if lows else current,
            range_pips=max(highs) - min(lows) if highs else 0.0,
            indicators=indicators,
            total_volume=sum(volumes) if volumes else 0.0,
            avg_volume=sum(volumes) / len(volumes) if volumes else 0.0,
        )
        fmt = self._formatter(request)
        return web.Response(
            body=fmt.format_analysis(report),
            content_type=fmt.content_type,
        )


class IndicatorsHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        period = request.query.get("period", "M1")
        indicator = request.query.get("indicator", "SMA")
        params_raw = request.query.get("params", "{}")
        import json

        params = json.loads(params_raw)
        from_ms = int(request.query.get("from", 0))
        to_ms = int(request.query.get("to", 9_999_999_999_999))
        values = await self.indicators.compute(symbol_id, period, indicator, params, from_ms, to_ms)
        fmt = self._formatter(request)
        return web.Response(
            body=fmt.format_indicators(values),
            content_type=fmt.content_type,
        )


class StatisticsHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        from_ms = int(request.query.get("from", 0))
        to_ms = int(request.query.get("to", 9_999_999_999_999))
        stats = await self.query.tick_statistics(symbol_id, from_ms, to_ms)
        if stats is None:
            raise web.HTTPNotFound()
        return web.json_response(
            {
                "symbol_id": stats.symbol_id,
                "from_ms": stats.from_ms,
                "to_ms": stats.to_ms,
                "tick_count": stats.tick_count,
                "ticks_per_second": stats.ticks_per_second,
                "bid_min": stats.bid_min,
                "bid_max": stats.bid_max,
                "bid_mean": stats.bid_mean,
                "ask_min": stats.ask_min,
                "ask_max": stats.ask_max,
                "ask_mean": stats.ask_mean,
                "spread_min": stats.spread_min,
                "spread_max": stats.spread_max,
                "spread_mean": stats.spread_mean,
                "vwap": stats.vwap,
            }
        )


class SymbolsHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbols = await self.query.available_symbols()
        return web.json_response(
            [
                {
                    "symbol_id": s.symbol_id,
                    "symbol_name": s.symbol_name,
                    "digits": s.digits,
                    "lot_size": s.lot_size,
                    "category": s.category,
                    "asset_class": s.asset_class,
                    "enabled": s.enabled,
                    "tick_count": s.tick_count,
                    "bar_count": s.bar_count,
                }
                for s in symbols
            ]
        )


class CoverageHandler(_HandlerBase):
    async def get(self, request: web.Request) -> web.Response:
        symbol_id = int(request.match_info["symbol_id"])
        coverage = await self.query.data_coverage(symbol_id)
        if coverage is None:
            raise web.HTTPNotFound()
        return web.json_response(
            {
                "symbol_id": coverage.symbol_id,
                "symbol_name": coverage.symbol_name,
                "tick_range": coverage.tick_range,
                "tick_count": coverage.tick_count,
                "bar_ranges": coverage.bar_ranges,
                "bar_counts": coverage.bar_counts,
                "depth_range": coverage.depth_range,
                "depth_count": coverage.depth_count,
                "snapshot_count": coverage.snapshot_count,
            }
        )


class PruneHandler(_HandlerBase):
    async def post(self, request: web.Request) -> web.Response:

        body = await request.json()
        table = body.get("table")
        older_than_ms = body.get("older_than_ms")
        max_delete = body.get("max_delete", 50_000)
        if not table or older_than_ms is None:
            raise web.HTTPBadRequest(text="Missing 'table' or 'older_than_ms'")
        deleted = await self.query.store.prune(table, older_than_ms, max_delete)
        return web.json_response({"table": table, "deleted": deleted})


def register_routes(app: web.Application) -> None:
    app.router.add_get(r"/api/market-data/price/{symbol_id:\d+}", PriceHandler(app).get)
    app.router.add_get(r"/api/market-data/book/{symbol_id:\d+}", BookHandler(app).get)
    app.router.add_get(r"/api/market-data/bar/{symbol_id:\d+}/{period}", BarHandler(app).get)
    app.router.add_get(r"/api/market-data/ticks/{symbol_id:\d+}", TicksHandler(app).get)
    app.router.add_get(r"/api/market-data/bars/{symbol_id:\d+}/{period}", BarsHandler(app).get)
    app.router.add_get(r"/api/market-data/depth/{symbol_id:\d+}", DepthHandler(app).get)
    app.router.add_get(r"/api/market-data/analysis/{symbol_id:\d+}", AnalysisHandler(app).get)
    app.router.add_get(r"/api/market-data/indicators/{symbol_id:\d+}", IndicatorsHandler(app).get)
    app.router.add_get(r"/api/market-data/statistics/{symbol_id:\d+}", StatisticsHandler(app).get)
    app.router.add_get("/api/market-data/symbols", SymbolsHandler(app).get)
    app.router.add_get(r"/api/market-data/coverage/{symbol_id:\d+}", CoverageHandler(app).get)
    app.router.add_post("/api/market-data/prune", PruneHandler(app).post)
