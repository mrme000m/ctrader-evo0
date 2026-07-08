"""Trading layer — order execution, position management, and convenience wrappers.

This package groups the trading-specific components of ``ctrader-openapi``.
It is an incremental optional extension of the core package; install it with::

    pip install ctrader-openapi[trading]

The actual implementations live in their historic locations to keep imports
backward-compatible; this module re-exports them under a clear feature boundary.
"""

from __future__ import annotations

from ctrader_openapi.client.execution import ExecutionManager
from ctrader_openapi.client.risk import RiskConfig, RiskManager, RiskViolation
from ctrader_openapi.convenience.account import TradingAccount

__all__ = [
    "ExecutionManager",
    "RiskConfig",
    "RiskManager",
    "RiskViolation",
    "TradingAccount",
]
