"""Asyncio client library for cTrader Open API.

The client is organised in incremental layers:

* **Core** — transport, protocol, events, config, models, session, state.
* **Trading** — :mod:`execution`, :mod:`risk`, plus the convenience wrapper.
* **Market data** — :mod:`market` subscriptions and the :mod:`storage` layer.
* **Indicators** — :mod:`indicators` on :mod:`series` (requires ``numpy``).

Each layer is an optional extension enabled via ``pip install`` extras:
``[trading]``, ``[market-data]``, ``[indicators]``.
"""

from __future__ import annotations

from typing import Any

from .auth import TokenManager
from .connection import MultiAccountConnection, MultiAccountSessionManager
from .events import AsyncEventBus, DeadLetterEntry, Signal
from .messages import MESSAGE_REGISTRY, get_message_class, get_payload_type
from .protocol import CTraderProtocolClient
from .session import CTraderSession
from .state import AccountStateManager
from .transport import AsyncTcpTransport, AsyncWsTransport, BaseTransport

# Optional layer lazy imports. Keeping these at module level via ``__getattr__``
# means the core package imports quickly while every public symbol remains
# importable from ``ctrader_openapi.client``.
_LAZY_CLIENT_IMPORTS: dict[str, tuple[str, str]] = {
    # Trading layer
    "ExecutionManager": ("ctrader_openapi.client.execution", "ExecutionManager"),
    "RiskConfig": ("ctrader_openapi.client.risk", "RiskConfig"),
    "RiskManager": ("ctrader_openapi.client.risk", "RiskManager"),
    "RiskViolation": ("ctrader_openapi.client.risk", "RiskViolation"),
    "BaseStrategy": ("ctrader_openapi.client.strategy", "BaseStrategy"),
    "StrategyManager": ("ctrader_openapi.client.strategy_manager", "StrategyManager"),
    "StrategyRiskError": ("ctrader_openapi.client.strategy", "StrategyRiskError"),
    "StrategyState": ("ctrader_openapi.client.strategy", "StrategyState"),
    # Market-data layer
    "MarketDataManager": ("ctrader_openapi.client.market", "MarketDataManager"),
    "TickStore": ("ctrader_openapi.storage.tick_store", "TickStore"),
    "NoOpTickStore": ("ctrader_openapi.storage.noop_store", "NoOpTickStore"),
    "SQLiteTickStore": ("ctrader_openapi.storage.sqlite_store", "SQLiteTickStore"),
    # Indicators layer
    "SMA": ("ctrader_openapi.client.indicators", "SMA"),
    "EMA": ("ctrader_openapi.client.indicators", "EMA"),
    "RSI": ("ctrader_openapi.client.indicators", "RSI"),
    "ATR": ("ctrader_openapi.client.indicators", "ATR"),
    "Indicator": ("ctrader_openapi.client.indicators", "Indicator"),
    "Condition": ("ctrader_openapi.client.indicators", "Condition"),
    "IndicatorCondition": ("ctrader_openapi.client.indicators", "IndicatorCondition"),
    "CrossCondition": ("ctrader_openapi.client.indicators", "CrossCondition"),
    "AndCondition": ("ctrader_openapi.client.indicators", "AndCondition"),
    "OrCondition": ("ctrader_openapi.client.indicators", "OrCondition"),
    "NotCondition": ("ctrader_openapi.client.indicators", "NotCondition"),
    "MTFCondition": ("ctrader_openapi.client.indicators", "MTFCondition"),
    "OHLCVSeries": ("ctrader_openapi.client.series", "OHLCVSeries"),
    "SeriesRegistry": ("ctrader_openapi.client.series", "SeriesRegistry"),
    # Observability
    "ClientMetrics": ("ctrader_openapi.client.metrics", "ClientMetrics"),
}


def __getattr__(name: str) -> Any:
    """Lazy import optional layer symbols from ``ctrader_openapi.client``."""
    if name in _LAZY_CLIENT_IMPORTS:
        module_path, attr_name = _LAZY_CLIENT_IMPORTS[name]
        module = __import__(module_path, fromlist=[attr_name], level=0)
        return getattr(module, attr_name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "TokenManager",
    "MultiAccountConnection",
    "MultiAccountSessionManager",
    "CTraderProtocolClient",
    "CTraderSession",
    "AccountStateManager",
    "AsyncTcpTransport",
    "AsyncWsTransport",
    "BaseTransport",
    "AsyncEventBus",
    "DeadLetterEntry",
    "Signal",
    "MESSAGE_REGISTRY",
    "get_message_class",
    "get_payload_type",
    # Optional layers (lazy imported)
    "ExecutionManager",
    "MarketDataManager",
    "RiskConfig",
    "RiskManager",
    "RiskViolation",
    "BaseStrategy",
    "StrategyManager",
    "StrategyRiskError",
    "StrategyState",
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
    "ClientMetrics",
    "TickStore",
    "NoOpTickStore",
    "SQLiteTickStore",
]
