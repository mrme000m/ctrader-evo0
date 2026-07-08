"""Indicators layer — technical analysis on OHLCV series.

This package is an incremental optional extension of the core package; it
requires ``numpy``. Install it with::

    pip install ctrader-openapi[indicators]

It is also pulled in by the ``[market-data]`` extra.
"""

from __future__ import annotations

from ctrader_openapi.client.indicators import (
    ATR,
    EMA,
    RSI,
    SMA,
    AndCondition,
    Condition,
    CrossCondition,
    Indicator,
    IndicatorCondition,
    MTFCondition,
    NotCondition,
    OrCondition,
)
from ctrader_openapi.client.series import OHLCVSeries, SeriesRegistry

__all__ = [
    "SMA",
    "EMA",
    "RSI",
    "ATR",
    "Indicator",
    "Condition",
    "IndicatorCondition",
    "CrossCondition",
    "AndCondition",
    "OrCondition",
    "NotCondition",
    "MTFCondition",
    "OHLCVSeries",
    "SeriesRegistry",
]
