"""Data persistence layer for market data.

Provides a pluggable :class:`TickStore` interface with a no-op default and an
SQLite backend, plus helpers for aggregating stored ticks into OHLCV bars.

Public API
----------
* :class:`TickStore` — abstract persistence interface
* :class:`NoOpTickStore` — default no-op implementation
* :class:`SQLiteTickStore` — disk-backed SQLite implementation
* :func:`period_to_seconds`, :func:`aggregate_ticks_to_bars` — bar aggregation helpers
"""

from __future__ import annotations

from ctrader_openapi.storage.aggregator import (
    aggregate_bars_to_bars,
    aggregate_ticks_to_bars,
    period_to_seconds,
)
from ctrader_openapi.storage.noop_store import NoOpTickStore
from ctrader_openapi.storage.sqlite_store import SQLiteTickStore
from ctrader_openapi.storage.tick_store import TickStore

__all__ = [
    "TickStore",
    "NoOpTickStore",
    "SQLiteTickStore",
    "aggregate_ticks_to_bars",
    "aggregate_bars_to_bars",
    "period_to_seconds",
]
