"""Output formatters for market data responses."""

from __future__ import annotations

import csv
import io
import json
from abc import ABC, abstractmethod
from typing import Any

from ctrader_openapi.common.models import Bar, SpotTick
from ctrader_openapi.market_data.models import (
    AnalysisReport,
    BookSnapshot,
    IndicatorValue,
)


class MarketDataFormatter(ABC):
    @abstractmethod
    def format_ticks(self, ticks: list[SpotTick]) -> str | bytes:
        ...

    @abstractmethod
    def format_bars(self, bars: list[Bar]) -> str | bytes:
        ...

    @abstractmethod
    def format_book(self, snapshot: BookSnapshot | None) -> str | bytes:
        ...

    @abstractmethod
    def format_indicators(self, values: list[IndicatorValue]) -> str | bytes:
        ...

    @abstractmethod
    def format_analysis(self, report: AnalysisReport) -> str | bytes:
        ...

    @property
    @abstractmethod
    def content_type(self) -> str:
        ...


class JSONFormatter(MarketDataFormatter):
    content_type = "application/json"

    def format_ticks(self, ticks: list[SpotTick]) -> str:
        return json.dumps(
            [self._tick_to_dict(t) for t in ticks], indent=2
        )

    def format_bars(self, bars: list[Bar]) -> str:
        return json.dumps(
            [self._bar_to_dict(b) for b in bars], indent=2
        )

    def format_book(self, snapshot: BookSnapshot | None) -> str:
        if snapshot is None:
            return "null"
        return json.dumps(
            {
                "symbol_id": snapshot.symbol_id,
                "timestamp_ms": snapshot.timestamp_ms,
                "bids": snapshot.bids,
                "asks": snapshot.asks,
                "spread": snapshot.spread,
                "mid": snapshot.mid,
                "depth_levels": snapshot.depth_levels,
                "total_bid_volume": snapshot.total_bid_volume,
                "total_ask_volume": snapshot.total_ask_volume,
                "imbalance": snapshot.imbalance,
            },
            indent=2,
        )

    def format_indicators(self, values: list[IndicatorValue]) -> str:
        return json.dumps(
            [
                {
                    "timestamp_ms": v.timestamp_ms,
                    "indicator": v.indicator,
                    "value": v.value,
                    "values": v.values,
                }
                for v in values
            ],
            indent=2,
        )

    def format_analysis(self, report: AnalysisReport) -> str:
        return json.dumps(
            {
                "symbol_id": report.symbol_id,
                "symbol_name": report.symbol_name,
                "period": report.period,
                "from_ms": report.from_ms,
                "to_ms": report.to_ms,
                "current_price": report.current_price,
                "price_change": report.price_change,
                "price_change_pct": report.price_change_pct,
                "period_high": report.period_high,
                "period_low": report.period_low,
                "range_pips": report.range_pips,
                "atr": report.atr,
                "stddev": report.stddev,
                "avg_spread": report.avg_spread,
                "total_volume": report.total_volume,
                "avg_volume": report.avg_volume,
                "vwap": report.vwap,
                "book_spread": report.book_spread,
                "book_imbalance": report.book_imbalance,
                "total_bid_volume": report.total_bid_volume,
                "total_ask_volume": report.total_ask_volume,
                "indicators": {
                    k: [
                        {"ts": v.timestamp_ms, "value": v.value}
                        if hasattr(v, "timestamp_ms")
                        else v
                        for v in vals
                    ]
                    for k, vals in report.indicators.items()
                },
            },
            indent=2,
        )

    @staticmethod
    def _tick_to_dict(t: SpotTick) -> dict[str, Any]:
        return {
            "symbol_id": t.symbol_id,
            "symbol_name": t.symbol_name,
            "timestamp_ms": t.timestamp_ms,
            "bid": t.bid,
            "ask": t.ask,
            "account_id": t.account_id,
        }

    @staticmethod
    def _bar_to_dict(b: Bar) -> dict[str, Any]:
        return {
            "symbol_id": b.symbol_id,
            "symbol_name": b.symbol_name,
            "period": b.period,
            "timestamp_ms": b.timestamp_ms,
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "account_id": b.account_id,
        }


class CSVFormatter(MarketDataFormatter):
    content_type = "text/csv"

    def format_ticks(self, ticks: list[SpotTick]) -> str:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["symbol_id", "symbol_name", "timestamp_ms", "bid", "ask", "account_id"])
        for t in ticks:
            writer.writerow([t.symbol_id, t.symbol_name, t.timestamp_ms, t.bid, t.ask, t.account_id])
        return out.getvalue()

    def format_bars(self, bars: list[Bar]) -> str:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["symbol_id", "symbol_name", "period", "timestamp_ms", "open", "high", "low", "close", "volume", "account_id"])
        for b in bars:
            writer.writerow([b.symbol_id, b.symbol_name, b.period, b.timestamp_ms, b.open, b.high, b.low, b.close, b.volume, b.account_id])
        return out.getvalue()

    def format_book(self, snapshot: BookSnapshot | None) -> str:
        if snapshot is None:
            return ""
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["side", "price", "size"])
        for p, s in snapshot.bids:
            writer.writerow(["bid", p, s])
        for p, s in snapshot.asks:
            writer.writerow(["ask", p, s])
        return out.getvalue()

    def format_indicators(self, values: list[IndicatorValue]) -> str:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["timestamp_ms", "indicator", "value"])
        for v in values:
            writer.writerow([v.timestamp_ms, v.indicator, v.value])
        return out.getvalue()

    def format_analysis(self, report: AnalysisReport) -> str:
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["metric", "value"])
        writer.writerow(["current_price", report.current_price])
        writer.writerow(["price_change", report.price_change])
        writer.writerow(["price_change_pct", report.price_change_pct])
        writer.writerow(["period_high", report.period_high])
        writer.writerow(["period_low", report.period_low])
        return out.getvalue()
