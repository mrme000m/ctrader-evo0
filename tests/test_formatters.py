"""Tests for market data formatters — JSON, CSV, AnalysisReport."""

from __future__ import annotations

import csv
import io
import json

from ctrader_openapi.common.models import Bar, SpotTick
from ctrader_openapi.market_data.formatters import (
    CSVFormatter,
    JSONFormatter,
)
from ctrader_openapi.market_data.models import (
    AnalysisReport,
    BookSnapshot,
    IndicatorValue,
)


def _tick(i: int) -> SpotTick:
    return SpotTick(
        symbol_id=1, symbol_name="EURUSD",
        bid=1.08500 + i * 0.00001, ask=1.08502 + i * 0.00001,
        timestamp_ms=1_700_000_000_000 + i, account_id=0,
    )


def _bar(i: int) -> Bar:
    return Bar(
        symbol_id=1, symbol_name="EURUSD", period="M1",
        open=1.08500, high=1.08560, low=1.08490, close=1.08540,
        volume=float(i + 1), timestamp_ms=1_700_000_000_000 + i * 60_000, account_id=0,
    )


class TestJSONFormatter:
    def test_format_ticks(self) -> None:
        fmt = JSONFormatter()
        ticks = [_tick(i) for i in range(3)]
        result = fmt.format_ticks(ticks)
        parsed = json.loads(result)
        assert isinstance(parsed, list)
        assert len(parsed) == 3
        assert parsed[0]["symbol_id"] == 1
        assert parsed[0]["bid"] > 0

    def test_format_bars(self) -> None:
        fmt = JSONFormatter()
        bars = [_bar(i) for i in range(5)]
        result = fmt.format_bars(bars)
        parsed = json.loads(result)
        assert isinstance(parsed, list)
        assert len(parsed) == 5
        assert parsed[0]["period"] == "M1"

    def test_format_book(self) -> None:
        fmt = JSONFormatter()
        book = BookSnapshot(
            symbol_id=1, timestamp_ms=1_700_000_000_000,
            bids=[(1.08500, 100_000.0)], asks=[(1.08520, 120_000.0)],
            spread=0.00020, mid=1.08510, depth_levels=1,
            total_bid_volume=100_000.0, total_ask_volume=120_000.0,
            imbalance=-0.0909, account_id=0,
        )
        result = fmt.format_book(book)
        parsed = json.loads(result)
        assert parsed["symbol_id"] == 1
        assert len(parsed["bids"]) == 1
        assert parsed["spread"] == 0.00020

    def test_format_indicators(self) -> None:
        fmt = JSONFormatter()
        values = [
            IndicatorValue(1, "M1", "SMA", {"period": 20}, 1_700_000_000_000, 1.08540),
        ]
        result = fmt.format_indicators(values)
        parsed = json.loads(result)
        assert isinstance(parsed, list)
        assert len(parsed) == 1
        assert parsed[0]["indicator"] == "SMA"

    def test_format_empty_ticks(self) -> None:
        fmt = JSONFormatter()
        result = fmt.format_ticks([])
        parsed = json.loads(result)
        assert parsed == []

    def test_content_type(self) -> None:
        assert JSONFormatter.content_type == "application/json"


class TestCSVFormatter:
    def test_format_ticks_csv(self) -> None:
        fmt = CSVFormatter()
        ticks = [_tick(i) for i in range(3)]
        result = fmt.format_ticks(ticks)
        reader = csv.reader(io.StringIO(result))
        rows = list(reader)
        # Header + 3 data rows
        assert len(rows) == 4
        assert rows[0][0] == "symbol_id"
        assert int(rows[1][0]) == 1  # symbol_id

    def test_format_bars_csv(self) -> None:
        fmt = CSVFormatter()
        bars = [_bar(i) for i in range(5)]
        result = fmt.format_bars(bars)
        reader = csv.reader(io.StringIO(result))
        rows = list(reader)
        assert len(rows) == 6  # header + 5 bars
        assert "open" in rows[0]

    def test_format_empty_ticks_csv(self) -> None:
        fmt = CSVFormatter()
        result = fmt.format_ticks([])
        reader = csv.reader(io.StringIO(result))
        rows = list(reader)
        assert len(rows) == 1  # header only

    def test_content_type(self) -> None:
        assert CSVFormatter.content_type == "text/csv"


class TestAnalysisReportFormatter:
    def test_format_analysis(self) -> None:
        fmt = JSONFormatter()
        report = AnalysisReport(
            symbol_id=1, symbol_name="EURUSD", period="H1",
            from_ms=1_700_000_000_000, to_ms=1_700_003_600_000,
            current_price=1.08540, price_change=0.00040, price_change_pct=0.037,
            period_high=1.08600, period_low=1.08400, range_pips=20.0,
            indicators={"SMA20": [
                IndicatorValue(1, "H1", "SMA", {"period": 20}, 1_700_000_000_000, 1.08520),
            ]},
            total_volume=50_000.0, avg_volume=5_000.0,
        )
        result = fmt.format_analysis(report)
        parsed = json.loads(result)
        assert parsed["symbol_id"] == 1
        assert parsed["current_price"] == 1.08540
        assert "SMA20" in parsed["indicators"]
        assert parsed["total_volume"] == 50_000.0

    def test_format_analysis_minimal(self) -> None:
        fmt = JSONFormatter()
        report = AnalysisReport(
            symbol_id=1, symbol_name="EURUSD", period="M1",
            from_ms=0, to_ms=0,
            current_price=1.08540, price_change=0.0, price_change_pct=0.0,
            period_high=1.08540, period_low=1.08540, range_pips=0.0,
        )
        result = fmt.format_analysis(report)
        parsed = json.loads(result)
        assert parsed["symbol_id"] == 1
