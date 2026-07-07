"""ctrader-openapi — All-in-one cTrader Open API client and server.

This package provides:

* **Client library** — asyncio transport, protobuf protocol, execution, market data
* **Auth layer** — OAuth token management, refresh, multi-account store
* **Real-time gateway** — WebSocket event fan-out for ALL accounts and environments
* **Built-in server** — aiohttp dashboard + REST API + WebSocket (optional)

Quick start (client only)::

    import asyncio
    from ctrader_openapi import CTraderHub

    async def main():
        hub = CTraderHub(client_id="...", client_secret="...")
        await hub.add_account(45020829, "access_token...", is_live=False)
        await hub.connect_all()
        hub.on_event(print)
        await asyncio.Event().wait()

    asyncio.run(main())

Quick start (built-in server)::

    export CTRADER_CLIENT_ID=...
    export CTRADER_CLIENT_SECRET=...
    ctrader-server

Sub-packages
------------
- :mod:`ctrader_openapi.common`     shared constants, models, enums, config
- :mod:`ctrader_openapi.client`     asyncio client library
- :mod:`ctrader_openapi.server`     reusable server components (optional)
- :mod:`ctrader_openapi.storage`    tick/bar persistence backends
"""

from __future__ import annotations

__version__ = "2.0.0"

# ── High-level façade ─────────────────────────────────────────────────────────

from ctrader_openapi.client.auth import TokenManager
from ctrader_openapi.client.connection import (
    MultiAccountConnection,
    MultiAccountSessionManager,
)
from ctrader_openapi.client.events import AsyncEventBus, Signal
from ctrader_openapi.client.execution import ExecutionManager
from ctrader_openapi.client.market import MarketDataManager
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.client.session import CTraderSession
from ctrader_openapi.client.state import AccountStateManager
from ctrader_openapi.client.transport import AsyncTcpTransport, AsyncWsTransport
from ctrader_openapi.common.config import CTRaderConfig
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
from ctrader_openapi.convenience.account import TradingAccount


class CTraderHub:
    """High-level façade for multi-account cTrader trading.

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

    Example
    -------
    .. code-block:: python

        hub = CTraderHub(client_id="...", client_secret="...")
        await hub.add_account(45020829, "token...", is_live=False)
        await hub.connect_all()
        hub.on_event(lambda e: print(e.event_type, e.payload))
    """

    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        transport_type: str = "tcp",
        cfg: CTRaderConfig | None = None,
    ):
        if cfg is not None:
            client_id = cfg.client_id
            client_secret = cfg.client_secret
            transport_type = cfg.transport.type
        self._manager = MultiAccountSessionManager(
            client_id=client_id,
            client_secret=client_secret,
            transport_type=transport_type,
        )

    # ── Properties ───────────────────────────────────────────────────────────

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

    # ─- Account management ──────────────────────────────────────────────────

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

    # ── Connection lifecycle ─────────────────────────────────────────────────

    async def connect_all(self) -> None:
        """Open both demo and live shared connections."""
        await self._manager.connect_all()

    async def disconnect_all(self) -> None:
        """Close all environment connections."""
        await self._manager.disconnect_all()

    def get_connection(self, is_live: bool) -> MultiAccountConnection:
        """Return the connection for an environment."""
        return self._manager.get_connection(is_live)

    # ── Market data ──────────────────────────────────────────────────────────

    async def subscribe_spots(
        self, account_id: int, symbol_ids: list[int], is_live: bool = False
    ) -> None:
        await self._manager.subscribe_spots(account_id, symbol_ids, is_live)

    async def subscribe_live_bars(
        self, account_id: int, symbol_id: int, period: str, is_live: bool = False
    ) -> None:
        conn = self._manager.get_connection(is_live)
        await conn.subscribe_live_bars(account_id, symbol_id, period)

    async def subscribe_depth(
        self, account_id: int, symbol_ids: list[int], is_live: bool = False
    ) -> None:
        conn = self._manager.get_connection(is_live)
        await conn.subscribe_depth(account_id, symbol_ids)

    # ── Exploration / queries ────────────────────────────────────────────────

    async def get_asset_list(self, account_id: int, is_live: bool = False):
        conn = self._manager.get_connection(is_live)
        return await conn.get_asset_list(account_id)

    async def get_asset_class_list(self, account_id: int, is_live: bool = False):
        conn = self._manager.get_connection(is_live)
        return await conn.get_asset_class_list(account_id)

    async def get_symbol_category_list(self, account_id: int, is_live: bool = False):
        conn = self._manager.get_connection(is_live)
        return await conn.get_symbol_category_list(account_id)

    async def get_symbols_for_conversion(
        self,
        account_id: int,
        first_asset_id: int,
        last_asset_id: int,
        is_live: bool = False,
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.get_symbols_for_conversion(
            account_id, first_asset_id, last_asset_id
        )

    async def get_cash_flow_history(
        self, account_id: int, from_timestamp: int, to_timestamp: int, is_live: bool = False
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.get_cash_flow_history(account_id, from_timestamp, to_timestamp)

    async def get_deal_list_by_position_id(
        self, account_id: int, position_id: int, is_live: bool = False
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.get_deal_list_by_position_id(account_id, position_id)

    async def get_order_list_by_position_id(
        self, account_id: int, position_id: int, is_live: bool = False
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.get_order_list_by_position_id(account_id, position_id)

    async def get_deal_offset_list(
        self, account_id: int, deal_id: int, is_live: bool = False
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.get_deal_offset_list(account_id, deal_id)

    async def get_margin_call_list(self, account_id: int, is_live: bool = False):
        conn = self._manager.get_connection(is_live)
        return await conn.get_margin_call_list(account_id)

    async def update_margin_call(
        self, account_id: int, margin_call, is_live: bool = False
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.update_margin_call(account_id, margin_call)

    async def get_dynamic_leverage_by_id(
        self, account_id: int, leverage_id: int, is_live: bool = False
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.get_dynamic_leverage_by_id(account_id, leverage_id)

    async def get_unrealized_pnl(self, account_id: int, is_live: bool = False):
        """Fetch unrealized PnL for an account."""
        conn = self._manager.get_connection(is_live)
        return await conn.execution.get_unrealized_pnl(account_id)

    async def get_expected_margin(
        self, account_id: int, symbol_id: int, volume_lots: float, is_live: bool = False
    ):
        """Calculate expected margin for a potential order."""
        conn = self._manager.get_connection(is_live)
        return await conn.execution.get_expected_margin(account_id, symbol_id, volume_lots)

    async def get_ctid_profile_by_token(self, access_token: str):
        """cTID profile is environment-agnostic; route via demo connection."""
        return await self.demo.get_ctid_profile_by_token(access_token)

    async def get_historical_bars(
        self,
        account_id: int,
        symbol_id: int,
        period: str,
        from_timestamp: int = 0,
        to_timestamp: int = 0,
        count: int = 0,
        is_live: bool = False,
    ):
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
    ):
        conn = self._manager.get_connection(is_live)
        return await conn.market_data.get_historical_ticks(
            account_id, symbol_id, from_timestamp, to_timestamp, quote_type
        )

    # ── Trading ──────────────────────────────────────────────────────────────

    async def send_order(
        self,
        account_id: int,
        symbol_id: int,
        trade_side: str,
        volume_lots: float,
        order_type: str = "MARKET",
        is_live: bool = False,
        **kwargs,
    ):
        """Place an order on the specified account."""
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
    ):
        """Close a position (fully or partially)."""
        conn = self._manager.get_connection(is_live)
        return await conn.execution.close_position(account_id, position_id, symbol_id, volume_lots)

    async def cancel_order(self, account_id: int, order_id: int, is_live: bool = False):
        """Cancel a pending order."""
        conn = self._manager.get_connection(is_live)
        return await conn.execution.cancel(account_id, order_id)

    async def amend_position_sltp(
        self,
        account_id: int,
        position_id: int,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        is_live: bool = False,
    ):
        """Amend SL/TP on an open position."""
        conn = self._manager.get_connection(is_live)
        return await conn.execution.amend_position_sltp(
            account_id, position_id, stop_loss, take_profit
        )

    # ── State / queries ──────────────────────────────────────────────────────

    def account_state(self, account_id: int) -> AccountState | None:
        """Return the live state for an account (positions, orders, exposure)."""
        for conn in (self.demo, self.live):
            state = conn.account_state.get(account_id)
            if state is not None:
                return state
        return None

    def get_symbol_info(self, account_id: int, symbol_id: int, is_live: bool = False) -> SymbolInfo | None:
        """Return cached symbol metadata."""
        conn = self._manager.get_connection(is_live)
        return conn.get_symbol_info(account_id, symbol_id)

    # ── Event subscription ───────────────────────────────────────────────────

    def on_event(self, handler) -> None:
        """Subscribe to all :class:`StreamEvent`s."""
        self._manager.event_bus.subscribe(StreamEvent, handler)

    def on_execution(self, handler) -> None:
        """Subscribe to :class:`ExecutionEvent`s only."""
        self._manager.event_bus.subscribe(ExecutionEvent, handler)

    def on_tick(self, handler) -> None:
        """Subscribe to :class:`SpotTick`s only."""
        self._manager.event_bus.subscribe(SpotTick, handler)

    def on_bar(self, handler) -> None:
        """Subscribe to :class:`Bar`s only."""
        self._manager.event_bus.subscribe(Bar, handler)

    def on_depth(self, handler) -> None:
        """Subscribe to :class:`DepthQuote`s only."""
        self._manager.event_bus.subscribe(DepthQuote, handler)

    def remove_handler(self, event_type, handler) -> None:
        """Remove a previously subscribed handler."""
        self._manager.event_bus.unsubscribe(event_type, handler)

    # ── Convenience ────────────────────────────────────────────────────────

    def account(self, account_id: int, is_live: bool = False):
        """Return a :class:`TradingAccount` convenience wrapper.

        The returned object provides intuitive, human-readable methods
        for every cTrader order type, automatic symbol-name resolution,
        and advanced features like trailing SL, guaranteed SL, and OCO
        brackets.

        Example::

            acct = hub.account(123)
            await acct.market_buy("EURUSD", 0.1, sl=1.0500, tp=1.0600)
            await acct.oco_bracket("EURUSD", entry=1.0500, stop=1.0450, limit=1.0600, lots=0.1)
        """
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
    "__version__",
]
