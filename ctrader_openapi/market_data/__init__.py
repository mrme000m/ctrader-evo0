"""Market data layer — optional extension for storage, query, indicators, streaming, and REST.

This sub-package is an incremental optional extension of the core package; it
gives you live spot/bar/depth subscriptions, tick/bar persistence, SQL-style
analytics, and the indicator service. Install with::

    pip install ctrader-openapi[market-data]

The ``[market-data]`` extra also installs ``[indicators]``.
"""

from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.formatters import (
    CSVFormatter,
    JSONFormatter,
    MarketDataFormatter,
)
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.models import (
    AnalysisReport,
    BookSnapshot,
    DataCoverage,
    IndicatorValue,
    PriceSnapshot,
    SymbolRegistryEntry,
    TickStatistics,
)
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.retention import RetentionManager
from ctrader_openapi.market_data.routes import register_routes
from ctrader_openapi.market_data.store import MarketDataStore
from ctrader_openapi.market_data.stream import MarketDataStream

__all__ = [
    "MarketDataStore",
    "OrderBookBuilder",
    "DataQueryService",
    "MarketDataStream",
    "IndicatorService",
    "RetentionManager",
    "register_routes",
    "BookSnapshot",
    "PriceSnapshot",
    "TickStatistics",
    "DataCoverage",
    "SymbolRegistryEntry",
    "IndicatorValue",
    "AnalysisReport",
    "MarketDataFormatter",
    "JSONFormatter",
    "CSVFormatter",
]
