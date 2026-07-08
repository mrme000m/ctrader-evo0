"""Response models for the market data layer."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class BookSnapshot:
    symbol_id: int
    timestamp_ms: int
    bids: list[tuple[float, float]]
    asks: list[tuple[float, float]]
    spread: float = 0.0
    mid: float = 0.0
    depth_levels: int = 0
    total_bid_volume: float = 0.0
    total_ask_volume: float = 0.0
    imbalance: float = 0.0
    account_id: int = 0


@dataclass(slots=True)
class PriceSnapshot:
    symbol_id: int
    symbol_name: str
    bid: float
    ask: float
    spread: float
    mid: float
    timestamp_ms: int
    change_from_open: float | None = None
    change_pct: float | None = None


@dataclass(slots=True)
class TickStatistics:
    symbol_id: int
    from_ms: int
    to_ms: int
    tick_count: int
    ticks_per_second: float
    bid_min: float
    bid_max: float
    bid_mean: float
    ask_min: float
    ask_max: float
    ask_mean: float
    spread_min: float
    spread_max: float
    spread_mean: float
    vwap: float


@dataclass(slots=True)
class DataCoverage:
    symbol_id: int
    symbol_name: str
    tick_range: tuple[int, int] | None
    tick_count: int
    bar_ranges: dict[str, tuple[int, int]]
    bar_counts: dict[str, int]
    depth_range: tuple[int, int] | None
    depth_count: int
    snapshot_count: int


@dataclass(slots=True)
class SymbolRegistryEntry:
    symbol_id: int
    symbol_name: str
    digits: int
    lot_size: int
    min_volume: int = 0
    step_volume: int = 0
    category: str | None = None
    asset_class: str | None = None
    enabled: bool = True
    first_tick_ms: int | None = None
    last_tick_ms: int | None = None
    first_bar_ms: int | None = None
    last_bar_ms: int | None = None
    tick_count: int = 0
    bar_count: int = 0
    updated_at: float = 0.0

    @classmethod
    def from_db_row(cls, row: dict[str, Any]) -> SymbolRegistryEntry:
        return cls(
            symbol_id=row["symbol_id"],
            symbol_name=row["symbol_name"],
            digits=row.get("digits", 5),
            lot_size=row.get("lot_size", 100_000),
            min_volume=row.get("min_volume", 0),
            step_volume=row.get("step_volume", 0),
            category=row.get("category"),
            asset_class=row.get("asset_class"),
            enabled=bool(row.get("enabled", 1)),
            first_tick_ms=row.get("first_tick_ms"),
            last_tick_ms=row.get("last_tick_ms"),
            first_bar_ms=row.get("first_bar_ms"),
            last_bar_ms=row.get("last_bar_ms"),
            tick_count=row.get("tick_count", 0),
            bar_count=row.get("bar_count", 0),
            updated_at=row.get("updated_at", 0.0),
        )


@dataclass(slots=True)
class IndicatorValue:
    symbol_id: int
    period: str
    indicator: str
    params: dict
    timestamp_ms: int
    value: float | None = None
    values: dict | None = None


@dataclass(slots=True)
class AnalysisReport:
    symbol_id: int
    symbol_name: str
    period: str
    from_ms: int
    to_ms: int
    current_price: float
    price_change: float
    price_change_pct: float
    period_high: float
    period_low: float
    range_pips: float
    atr: float | None = None
    stddev: float | None = None
    avg_spread: float | None = None
    indicators: dict[str, list[IndicatorValue]] = field(default_factory=dict)
    total_volume: float = 0.0
    avg_volume: float = 0.0
    vwap: float | None = None
    book_spread: float | None = None
    book_imbalance: float | None = None
    total_bid_volume: float | None = None
    total_ask_volume: float | None = None
