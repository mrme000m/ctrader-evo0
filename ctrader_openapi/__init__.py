"""ctrader-openapi — Layered cTrader Open API client and server.

The package is organised as a small core plus well-defined optional layers:

Core install (``ctrader-openapi``)
----------------------------------
Transport, protobuf protocol, shared multi-account connection, event bus,
configuration, domain models, OAuth token management, and account state.

Optional layers
---------------
- ``[trading]``      — order execution, position management, risk checks,
                       and the :class:`TradingAccount` convenience wrapper.
- ``[market-data]``  — live spot/bar/depth subscriptions, tick/bar storage,
                       query/analytics and the indicator service.
- ``[indicators]``   — technical indicators on OHLCV series (requires numpy).
- ``[auth]``         — user identity, encrypted token vault, account linking.
- ``[server]``       — aiohttp dashboard, REST API + WebSocket gateway.
- ``[all]``          — every layer above.

Quick start (core only)::

    import asyncio
    from ctrader_openapi import CTraderHub

    async def main():
        hub = CTraderHub(client_id="...", client_secret="...")
        await hub.add_account(45020829, "access_token...", is_live=False)
        await hub.connect_all()
        hub.on_event(print)
        await asyncio.Event().wait()

    asyncio.run(main())

Quick start with optional layers::

    hub = CTraderHub(
        client_id="...",
        client_secret="...",
        features={"trading": True, "market_data": True},
    )
    await hub.subscribe_spots(45020829, [1, 2, 3])
    await hub.send_order(45020829, 1, "BUY", 0.01)
"""

from __future__ import annotations

from typing import Any

__version__ = "2.0.0"

# ── Core layer (always available) ────────────────────────────────────────────

from ctrader_openapi.client.auth import TokenManager
from ctrader_openapi.client.connection import (
    MultiAccountConnection,
    MultiAccountSessionManager,
)
from ctrader_openapi.client.events import AsyncEventBus, Signal
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.client.session import CTraderSession
from ctrader_openapi.client.state import AccountStateManager
from ctrader_openapi.client.transport import AsyncTcpTransport, AsyncWsTransport
from ctrader_openapi.common.config import CTRaderConfig
from ctrader_openapi.common.exceptions import FeatureNotAvailable
from ctrader_openapi.common.models import (
    AccountSnapshot,
    AccountState,
    Bar,
    CashFlowEntry,
    CtidProfile,
    DealEntry,
    DepthQuote,
    DynamicLeverageInfo,
    ExecutionEvent,
    MarginCallThreshold,
    OrderEntry,
    OrderRequest,
    SpotTick,
    StreamEvent,
    SymbolInfo,
)
from ctrader_openapi.features import normalize_features

# Maps public names to their optional module paths for lazy import.
_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    # Trading layer
    "ExecutionManager": ("ctrader_openapi.client.execution", "ExecutionManager"),
    "RiskConfig": ("ctrader_openapi.client.risk", "RiskConfig"),
    "RiskManager": ("ctrader_openapi.client.risk", "RiskManager"),
    "RiskViolation": ("ctrader_openapi.client.risk", "RiskViolation"),
    "TradingAccount": ("ctrader_openapi.convenience.account", "TradingAccount"),
    # Market-data / indicators layer
    "MarketDataManager": ("ctrader_openapi.client.market", "MarketDataManager"),
    "SMA": ("ctrader_openapi.client.indicators", "SMA"),
    "EMA": ("ctrader_openapi.client.indicators", "EMA"),
    "RSI": ("ctrader_openapi.client.indicators", "RSI"),
    "ATR": ("ctrader_openapi.client.indicators", "ATR"),
    "Indicator": ("ctrader_openapi.client.indicators", "Indicator"),
    "Condition": ("ctrader_openapi.client.indicators", "Condition"),
    "IndicatorCondition": (
        "ctrader_openapi.client.indicators",
        "IndicatorCondition",
    ),
    "CrossCondition": ("ctrader_openapi.client.indicators", "CrossCondition"),
    "AndCondition": ("ctrader_openapi.client.indicators", "AndCondition"),
    "OrCondition": ("ctrader_openapi.client.indicators", "OrCondition"),
    "NotCondition": ("ctrader_openapi.client.indicators", "NotCondition"),
    "MTFCondition": ("ctrader_openapi.client.indicators", "MTFCondition"),
    "OHLCVSeries": ("ctrader_openapi.client.series", "OHLCVSeries"),
    "SeriesRegistry": ("ctrader_openapi.client.series", "SeriesRegistry"),
    "ClientMetrics": ("ctrader_openapi.client.metrics", "ClientMetrics"),
}


def __getattr__(name: str) -> Any:
    """Lazy import for optional layer symbols."""
    if name in _LAZY_IMPORTS:
        module_path, attr_name = _LAZY_IMPORTS[name]
        module = __import__(module_path, fromlist=[attr_name], level=0)
        return getattr(module, attr_name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


class CTraderHub:
    """High-level façade for multi-account cTrader connections.

    The base class always provides account management, shared connections,
    and event routing. Optional behaviour (trading, market data) is controlled
    with ``features`` and is enabled by default for backwards compatibility.

    Parameters
    ----------
    client_id:
        cTrader App Client ID.
    client_secret:
        cTrader App Client Secret.
    transport_type:
        ``"tcp"`` (default) or ``"ws"``.
    cfg:
        Optional full configuration object. When provided, ``client_id`` and
        ``client_secret`` are read from it.
    features:
        Optional feature flags. Defaults enable all features for backwards
        compatibility. Use ``{"trading": False, "market_data": False}`` to
        start from the minimal core and opt in only what you need.
    """

    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        transport_type: str = "tcp",
        cfg: CTRaderConfig | None = None,
        features: dict[str, bool] | None = None,
    ):
        if cfg is not None:
            client_id = cfg.client_id
            client_secret = cfg.client_secret
            transport_type = cfg.transport.type
        self._features = normalize_features(features)
        self._manager = MultiAccountSessionManager(
            client_id=client_id,
            client_secret=client_secret,
            transport_type=transport_type,
            features=self._features,
        )

    @property
    def event_bus(self) -> AsyncEventBus:
        return self._manager.event_bus

    @property
    def connected(self) -> bool:
        """True if either demo or live connection is active."""
        return self._manager.demo.is_connected or self._manager.live.is_connected

    @property
    def demo(self) -> MultiAccountConnection:
        return self._manager.demo

    @property
    def live(self) -> MultiAccountConnection:
        return self._manager.live

    @property
    def features(self) -> dict[str, bool]:
        return dict(self._features)

    # ── Account management (core) ──────────────────────────────────────────

    async def add_account(
        self,
        account_id: int,
        access_token: str,
        is_live: bool = False,
        metadata: dict | None = None,
    ) -> bool:
        """Register and authorize an account on the correct environment."""
        return await self._manager.add_account(
            account_id=account_id,
            access_token=access_token,
            is_live=is_live,
            metadata=metadata,
        )

    async def add_accounts(self, accounts: list[dict]) -> dict[int, bool]:
        """Bulk-add accounts grouped by environment."""
        return await self._manager.add_accounts(accounts)

    async def remove_account(self, account_id: int, is_live: bool = False) -> None:
        """Remove an account and clean up its subscriptions."""
        conn = self._manager.get_connection(is_live)
        await conn.remove_account(account_id)

    # ── Connection lifecycle (core) ────────────────────────────────────────

    async def connect_all(self) -> None:
        """Open both demo and live shared connections."""
        await self._manager.connect_all()

    async def disconnect_all(self) -> None:
        """Close all environment connections."""
        await self._manager.disconnect_all()

    def get_connection(self, is_live: bool) -> MultiAccountConnection:
        """Return the connection for an environment."""
        return self._manager.get_connection(is_live)

    # ── Market data feature ──────────────────────────────────────────────────

    def _require_market_data(self) -> None:
        if not self._features.get("market_data"):
            raise FeatureNotAvailable(
                "Market-data features are disabled. "
                "Install with: pip install ctrader-openapi[market-data]"
            )

    async def subscribe_spots(
        self, account_id: int, symbol_ids: list[int], is_live: bool = False
    ) -> None:
        self._require_market_data()
        await self._manager.subscribe_spots(account_id, symbol_ids, is_live)

    async def subscribe_live_bars(
        self, account_id: int, symbol_id: int, period: str, is_live: bool = False
    ) -> None:
        self._require_market_data()
        conn = self._manager.get_connection(is_live)
        await conn.subscribe_live_bars(account_id, symbol_id, period)

    async def subscribe_depth(
        self, account_id: int, symbol_ids: list[int], is_live: bool = False
    ) -> None:
        self._require_market_data()
        conn = self._manager.get_connection(is_live)
        await conn.subscribe_depth(account_id, symbol_ids)

    async def get_historical_bars(
        self,
        account_id: int,
        symbol_id: int,
        period: str,
        from_timestamp: int = 0,
        to_timestamp: int = 0,
        count: int = 0,
        is_live: bool = False,
    ) -> Any:
        self._require_market_data()
        conn = self._manager.get_connection(is_live)
        return await conn.market_data.get_historical_bars(
            account_id, symbol_id, period, from_timestamp, to_timestamp, count
        )

    async def get_historical_ticks(
        self,
        account_id: int,
        symbol_id: int,
        from_timestamp: int,
        to_timestamp: int,
        quote_type: int = 1,
        is_live: bool = False,
    ) -> Any:
        self._require_market_data()
        conn = self._manager.get_connection(is_live)
        return await conn.market_data.get_historical_ticks(
            account_id, symbol_id, from_timestamp, to_timestamp, quote_type
        )

    # ── Trading feature ──────────────────────────────────────────────────────

    def _require_trading(self) -> None:
        if not self._features.get("trading"):
            raise FeatureNotAvailable(
                "Trading features are disabled. "
                "Install with: pip install ctrader-openapi[trading]"
            )

    async def send_order(
        self,
        account_id: int,
        symbol_id: int,
        trade_side: str,
        volume_lots: float,
        order_type: str = "MARKET",
        is_live: bool = False,
        **kwargs: Any,
    ) -> Any:
        """Place an order on the specified account."""
        self._require_trading()
        return await self._manager.send_order(
            account_id=account_id,
            symbol_id=symbol_id,
            trade_side=trade_side,
            volume_lots=volume_lots,
            order_type=order_type,
            is_live=is_live,
            **kwargs,
        )

    async def close_position(
        self,
        account_id: int,
        position_id: int,
        symbol_id: int,
        volume_lots: float | None = None,
        is_live: bool = False,
    ) -> Any:
        """Close a position (fully or partially)."""
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.execution.close_position(
            account_id, position_id, symbol_id, volume_lots
        )

    async def cancel_order(
        self, account_id: int, order_id: int, is_live: bool = False
    ) -> Any:
        """Cancel a pending order."""
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.execution.cancel(account_id, order_id)

    async def amend_position_sltp(
        self,
        account_id: int,
        position_id: int,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        is_live: bool = False,
    ) -> Any:
        """Amend SL/TP on an open position."""
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.execution.amend_position_sltp(
            account_id, position_id, stop_loss, take_profit
        )

    # ── Exploration / queries (trading feature: execution dependency) ──────────

    async def get_asset_list(
        self, account_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_asset_list(account_id)

    async def get_asset_class_list(
        self, account_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_asset_class_list(account_id)

    async def get_symbol_category_list(
        self, account_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_symbol_category_list(account_id)

    async def get_symbols_for_conversion(
        self,
        account_id: int,
        first_asset_id: int,
        last_asset_id: int,
        is_live: bool = False,
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_symbols_for_conversion(
            account_id, first_asset_id, last_asset_id
        )

    async def get_cash_flow_history(
        self,
        account_id: int,
        from_timestamp: int,
        to_timestamp: int,
        is_live: bool = False,
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_cash_flow_history(
            account_id, from_timestamp, to_timestamp
        )

    async def get_deal_list_by_position_id(
        self, account_id: int, position_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_deal_list_by_position_id(account_id, position_id)

    async def get_order_list_by_position_id(
        self, account_id: int, position_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_order_list_by_position_id(account_id, position_id)

    async def get_deal_offset_list(
        self, account_id: int, deal_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_deal_offset_list(account_id, deal_id)

    async def get_margin_call_list(
        self, account_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_margin_call_list(account_id)

    async def update_margin_call(
        self,
        account_id: int,
        margin_call: Any,
        is_live: bool = False,
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.update_margin_call(account_id, margin_call)

    async def get_dynamic_leverage_by_id(
        self, account_id: int, leverage_id: int, is_live: bool = False
    ) -> Any:
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.get_dynamic_leverage_by_id(account_id, leverage_id)

    async def get_unrealized_pnl(
        self, account_id: int, is_live: bool = False
    ) -> Any:
        """Fetch unrealized PnL for an account."""
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.execution.get_unrealized_pnl(account_id)

    async def get_expected_margin(
        self,
        account_id: int,
        symbol_id: int,
        volume_lots: float,
        is_live: bool = False,
    ) -> Any:
        """Calculate expected margin for a potential order."""
        self._require_trading()
        conn = self._manager.get_connection(is_live)
        return await conn.execution.get_expected_margin(account_id, symbol_id, volume_lots)

    async def get_ctid_profile_by_token(self, access_token: str) -> Any:
        """cTID profile is environment-agnostic; route via demo connection."""
        self._require_trading()
        return await self.demo.get_ctid_profile_by_token(access_token)

    # ── State / queries (core) ───────────────────────────────────────────────

    def account_state(self, account_id: int) -> AccountState | None:
        """Return the live state for an account (positions, orders, exposure)."""
        for conn in (self.demo, self.live):
            state = conn.account_state.get(account_id)
            if state is not None:
                return state
        return None

    def get_symbol_info(
        self, account_id: int, symbol_id: int, is_live: bool = False
    ) -> SymbolInfo | None:
        """Return cached symbol metadata."""
        conn = self._manager.get_connection(is_live)
        return conn.get_symbol_info(account_id, symbol_id)

    # ── Event subscription (core) ────────────────────────────────────────────

    def on_event(self, handler: Any) -> None:
        """Subscribe to all :class:`StreamEvent`s."""
        self._manager.event_bus.subscribe(StreamEvent, handler)

    def on_execution(self, handler: Any) -> None:
        """Subscribe to :class:`ExecutionEvent`s only."""
        self._manager.event_bus.subscribe(ExecutionEvent, handler)

    def on_tick(self, handler: Any) -> None:
        """Subscribe to :class:`SpotTick`s only."""
        self._require_market_data()
        self._manager.event_bus.subscribe(SpotTick, handler)

    def on_bar(self, handler: Any) -> None:
        """Subscribe to :class:`Bar`s only."""
        self._require_market_data()
        self._manager.event_bus.subscribe(Bar, handler)

    def on_depth(self, handler: Any) -> None:
        """Subscribe to :class:`DepthQuote`s only."""
        self._require_market_data()
        self._manager.event_bus.subscribe(DepthQuote, handler)

    def remove_handler(self, event_type: Any, handler: Any) -> None:
        """Remove a previously subscribed handler."""
        self._manager.event_bus.unsubscribe(event_type, handler)

    # ── Convenience (trading feature) ────────────────────────────────────────

    def account(self, account_id: int, is_live: bool = False) -> Any:
        """Return a :class:`TradingAccount` convenience wrapper.

        Provides intuitive, human-readable methods for every cTrader order type,
        automatic symbol-name resolution, and advanced features like trailing SL,
        guaranteed SL, and OCO brackets.
        """
        self._require_trading()
        from ctrader_openapi.convenience.account import TradingAccount

        return TradingAccount(self, account_id, is_live)


__all__ = [
    "CTraderHub",
    "CTRaderConfig",
    "CTraderSession",
    "TradingAccount",
    "MultiAccountSessionManager",
    "MultiAccountConnection",
    "CTraderProtocolClient",
    "ExecutionManager",
    "MarketDataManager",
    "AccountStateManager",
    "AsyncEventBus",
    "Signal",
    "TokenManager",
    "AsyncTcpTransport",
    "AsyncWsTransport",
    "StreamEvent",
    "ExecutionEvent",
    "SpotTick",
    "Bar",
    "DepthQuote",
    "SymbolInfo",
    "OrderRequest",
    "AccountState",
    "AccountSnapshot",
    "CashFlowEntry",
    "DealEntry",
    "OrderEntry",
    "MarginCallThreshold",
    "DynamicLeverageInfo",
    "CtidProfile",
    "RiskConfig",
    "RiskManager",
    "RiskViolation",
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
    "FeatureNotAvailable",
    "__version__",
]
