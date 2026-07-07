"""Asyncio client library for cTrader Open API.

The client is organised in layers:

* :mod:`ctrader_openapi.client.transport` — raw TLS TCP / WebSocket I/O
* :mod:`ctrader_openapi.client.protocol` — protobuf framing + request/response correlation
* :mod:`ctrader_openapi.client.auth` — OAuth token persistence and refresh
* :mod:`ctrader_openapi.client.connection` — multi-account shared connection
* :mod:`ctrader_openapi.client.market` — subscriptions and event normalisation
* :mod:`ctrader_openapi.client.execution` — order routing and rate limits
* :mod:`ctrader_openapi.client.risk` — pre-trade risk checks
* :mod:`ctrader_openapi.client.strategy` — event-driven strategy base class
* :mod:`ctrader_openapi.client.indicators` — technical indicators
"""

from __future__ import annotations

from .auth import TokenManager
from .connection import MultiAccountConnection, MultiAccountSessionManager
from .events import AsyncEventBus, DeadLetterEntry, Signal
from .execution import ExecutionManager
from .indicators import (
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
from .market import MarketDataManager
from .messages import MESSAGE_REGISTRY, get_message_class, get_payload_type
from .metrics import ClientMetrics
from .protocol import CTraderProtocolClient
from .risk import RiskConfig, RiskManager, RiskViolation
from .series import OHLCVSeries, SeriesRegistry
from .session import CTraderSession
from .state import AccountStateManager
from .strategy import BaseStrategy, StrategyRiskError, StrategyState
from .strategy_manager import StrategyManager
from .transport import AsyncTcpTransport, AsyncWsTransport, BaseTransport

__all__ = [
    "TokenManager",
    "MultiAccountConnection",
    "MultiAccountSessionManager",
    "ExecutionManager",
    "MarketDataManager",
    "CTraderProtocolClient",
    "RiskConfig",
    "RiskManager",
    "RiskViolation",
    "CTraderSession",
    "AccountStateManager",
    "BaseStrategy",
    "StrategyManager",
    "StrategyRiskError",
    "StrategyState",
    "AsyncTcpTransport",
    "AsyncWsTransport",
    "BaseTransport",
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
    "AsyncEventBus",
    "DeadLetterEntry",
    "Signal",
    "MESSAGE_REGISTRY",
    "get_message_class",
    "get_payload_type",
    "ClientMetrics",
]
