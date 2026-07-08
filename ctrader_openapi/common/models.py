"""Domain models shared across the framework.

All dataclasses are deliberately lightweight so they can be created thousands
of times per second on real-time event streams without overhead.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class TokenData:
    """Persisted OAuth token data."""

    access_token: str
    refresh_token: str
    expires_at: float  # Unix timestamp


@dataclass(slots=True)
class SymbolInfo:
    """Cached symbol metadata.

    Volume-like fields are stored in real base-currency units (e.g. ``100_000``
    for one standard Forex lot).  The cTrader protobuf layer encodes these in
    hundredths of a unit, so conversion helpers in :mod:`~ctrader_openapi.common.utils`
    multiply/divide by 100 when crossing the wire.
    """

    symbol_id: int
    name: str
    digits: int = 5
    pip_size: float = 0.00001
    min_volume: int = 0          # real units
    step_volume: int = 0         # real units
    lot_size: int = 100_000      # real units
    enabled: bool = True
    max_volume: int = 0          # real units (0 = unknown)


@dataclass(slots=True)
class SpotTick:
    """Normalised spot price tick."""

    symbol_id: int
    symbol_name: str
    bid: float
    ask: float
    timestamp_ms: int
    account_id: int = 0


@dataclass(slots=True)
class Bar:
    """Completed OHLCV bar (trendbar)."""

    symbol_id: int
    symbol_name: str
    period: str  # "M1", "H1", etc.
    open: float
    high: float
    low: float
    close: float
    volume: float
    timestamp_ms: int
    account_id: int = 0


@dataclass(slots=True)
class DepthQuote:
    """One Level-II quote entry."""

    quote_id: int
    symbol_id: int
    type: str  # "BID" or "ASK"
    price: float
    size: float
    account_id: int = 0
    timestamp_ms: int = 0


@dataclass(slots=True)
class ExecutionEvent:
    """Normalised trading execution event.

    Covers order acceptance, fills, cancellations, position open/close, and
    error transitions.  The original protobuf message is optionally retained
    for advanced inspection.
    """

    event_type: str
    account_id: int
    environment: str = "demo"
    order_id: int | None = None
    position_id: int | None = None
    deal_id: int | None = None
    symbol_id: int | None = None
    symbol_name: str | None = None
    side: str | None = None
    order_type: str | None = None
    volume_lots: float = 0.0
    price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    error_code: str | None = None
    is_server_event: bool = False
    raw: Any = None


@dataclass
class OrderRequest:
    """A request to place or modify an order.

    Prices for limit, stop, SL and TP are absolute floating-point prices as
    expected by the cTrader protobuf layer.  ``relative_stop_loss`` and
    ``relative_take_profit`` may be provided instead of absolute values if you
    prefer distance-based protections in price units (e.g. pips) which will be
    converted to the protobuf relative encoding automatically when supported.
    """

    account_id: int
    symbol_id: int
    order_type: str  # "MARKET" | "LIMIT" | "STOP" | "STOP_LIMIT"
    trade_side: str  # "BUY" | "SELL"
    volume_lots: float
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    relative_stop_loss: float | None = None   # price distance, e.g. 0.00050
    relative_take_profit: float | None = None
    client_order_id: str | None = None
    time_in_force: str | None = None
    label: str | None = None
    comment: str | None = None
    expiration_timestamp: int | None = None  # Unix ms
    position_id: int | None = None           # For closing orders / position-linked orders
    slippage_in_points: int | None = None    # For MARKET_RANGE / STOP_LIMIT
    base_slippage_price: float | None = None  # For MARKET_RANGE orders
    guaranteed_stop_loss: bool | None = None
    trailing_stop_loss: bool | None = None
    stop_trigger_method: str | None = None   # "TRADE" | "OPPOSITE" | "DOUBLE_TRADE" | "DOUBLE_OPPOSITE"

    def __post_init__(self) -> None:
        self.order_type = self.order_type.upper()
        self.trade_side = self.trade_side.upper()


@dataclass(slots=True)
class OpenPosition:
    """Current open position as returned by reconcile or event tracking."""

    position_id: int
    account_id: int
    symbol_id: int
    symbol_name: str
    side: str
    volume_lots: float
    open_price: float
    stop_loss: float | None = None
    take_profit: float | None = None
    swap: float = 0.0
    commission: float = 0.0
    used_margin: float = 0.0


@dataclass(slots=True)
class Order:
    """Pending order as returned by reconcile or order details."""

    order_id: int
    account_id: int
    symbol_id: int
    symbol_name: str
    side: str
    order_type: str
    volume_lots: float
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    status: str = "ACCEPTED"


@dataclass
class AccountSnapshot:
    """Complete trading-account snapshot."""

    account_id: int
    environment: str
    balance: float = 0.0
    equity: float = 0.0
    margin: float = 0.0
    free_margin: float = 0.0
    unrealized_pnl: float = 0.0
    money_digits: int = 2
    currency: str = ""
    leverage: float = 0.0
    positions: list[OpenPosition] = field(default_factory=list)
    pending_orders: list[Order] = field(default_factory=list)


@dataclass
class AccountState:
    """Live, mutable state for a single trading account.

    This container is the single source of truth for an account's positions,
    orders, exposure, and financial metrics.  It is updated atomically by
    reconciliation and execution events.
    """

    account_id: int
    environment: str = "demo"

    symbols: dict[int, SymbolInfo] = field(default_factory=dict)
    positions: dict[int, OpenPosition] = field(default_factory=dict)
    orders: dict[int, Order] = field(default_factory=dict)
    exposure: dict[int, float] = field(default_factory=dict)

    balance: float = 0.0
    equity: float = 0.0
    margin: float = 0.0
    free_margin: float = 0.0

    authorized: bool = False
    last_reconciled: float = 0.0

    tick_count: int = 0
    event_count: int = 0
    last_event_time: float = 0.0

    def position_for_symbol(self, symbol_id: int) -> OpenPosition | None:
        """Find an open position for a symbol (assumes one position per symbol)."""
        for pos in self.positions.values():
            if pos.symbol_id == symbol_id:
                return pos
        return None

    @property
    def total_exposure_lots(self) -> float:
        return sum(abs(v) for v in self.exposure.values())

    @property
    def position_count(self) -> int:
        return len(self.positions)

    @property
    def order_count(self) -> int:
        return len(self.orders)


@dataclass(slots=True)
class ExpectedMargin:
    """Expected margin for a given volume on a symbol."""

    volume: int
    buy_margin: float
    sell_margin: float


@dataclass(slots=True)
class PositionUnrealizedPnL:
    """Unrealized PnL for an open position."""

    position_id: int
    gross_pnl: float
    net_pnl: float


@dataclass(slots=True, frozen=True)
class StreamEvent:
    """Normalised event emitted by the multi-account manager.

    Every event is tagged with its originating environment and account so that
    a single consumer (WebSocket, strategy, logger) can safely demultiplex a
    mixed stream of demo and live activity.
    """

    event_type: str
    environment: str  # "demo" or "live"
    account_id: int
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: float = 0.0


@dataclass(slots=True, frozen=True)
class AssetInfo:
    """A single asset from the cTrader asset list."""

    asset_id: int
    name: str = ""
    display_name: str = ""


@dataclass(slots=True, frozen=True)
class AssetClass:
    """A single asset class entry."""

    id: int
    name: str = ""


@dataclass(slots=True, frozen=True)
class SymbolCategory:
    """A single symbol category entry."""

    id: int
    name: str = ""
    is_default: bool = False


@dataclass(slots=True, frozen=True)
class ConversionSymbol:
    """A symbol available for currency conversion between two assets."""

    symbol_id: int
    symbol_name: str = ""


@dataclass(slots=True)
class RiskAlert:
    """Event emitted when a strategy or risk rule blocks an action.

    Published to the event bus so dashboards, logging, and agent hooks can
    react to trading safety events in a uniform way.
    """

    alert_type: str  # "risk_violation" | "circuit_breaker" | "strategy_error"
    account_id: int
    strategy_name: str
    message: str
    symbol_id: int | None = None
    details: dict[str, Any] = field(default_factory=dict)
    timestamp: float = field(default_factory=time.time)


# ── Account / query result models ────────────────────────────────────────────


@dataclass(slots=True)
class CashFlowEntry:
    """A single deposit/withdrawal from the cash-flow history."""

    operation_type: str  # "DEPOSIT" | "WITHDRAWAL" | "BONUS" | ...
    amount: float
    balance_after: float
    timestamp_ms: int
    operation_id: int = 0


@dataclass(slots=True)
class DealEntry:
    """A deal (filled trade) from a deal list query."""

    deal_id: int
    position_id: int
    symbol_id: int
    side: str
    volume_lots: float
    execution_price: float
    timestamp_ms: int
    commission: float = 0.0
    swap: float = 0.0
    profit: float = 0.0


@dataclass(slots=True)
class OrderEntry:
    """A pending order from an order list query."""

    order_id: int
    symbol_id: int
    side: str
    order_type: str
    volume_lots: float
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    status: str = "ACCEPTED"


@dataclass(slots=True)
class MarginCallThreshold:
    """A margin-call level threshold for an account."""

    margin_call_type: str
    margin_level_threshold: float
    utc_last_update_timestamp: int = 0


@dataclass(slots=True)
class DynamicLeverageInfo:
    """Dynamic leverage configuration for an account."""

    leverage_id: int
    title: str = ""
    tiers: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class CtidProfile:
    """cTID profile information."""

    ctid_trader_account_id: int
    first_name: str = ""
    last_name: str = ""
    email: str = ""
    country: str = ""
    preferred_language: str = ""
    is_deleted: bool = False
