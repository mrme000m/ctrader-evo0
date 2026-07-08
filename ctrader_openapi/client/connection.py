"""Multi-account shared connection and session manager.

This module is the heart of the foundation: it demonstrates and implements how
one cTrader Open API application can trade on **many accounts** over **a single
TLS/WebSocket connection per environment** (demo or live).

Architecture
------------
* One ``MultiAccountConnection`` per environment (demo/live).
* Each connection authenticates the application once via TCP with
  ``ProtoOAApplicationAuthReq`` (client_id + client_secret).
* Every authorized account is added with ``ProtoOAAccountAuthReq``
  (account_id + access_token) on the same socket.
  The access_token is a **cTrader Open API token** from
  ``https://openapi.ctrader.com/apps/token`` — NOT a Spotware Connect token.
* All requests, responses, and events carry ``ctidTraderAccountId`` so a single
  consumer can safely demux a mixed account stream.
* ``MultiAccountSessionManager`` owns both environment connections and routes
  calls to the correct one.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Any, cast

from ctrader_openapi.client._protocol_helpers import (
    _env_name,
    _money_divisor,
    _order_type_value,
    _side_from,
    _symbol_id_from,
    _volume_from,
)
from ctrader_openapi.client.connection_orchestrator import ConnectionOrchestrator
from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.client.metrics import ClientMetrics
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.client.state import AccountStateManager

if TYPE_CHECKING:
    from ctrader_openapi.client.execution import ExecutionManager
    from ctrader_openapi.client.market import MarketDataManager
    from ctrader_openapi.client.risk import RiskConfig, RiskManager
from ctrader_openapi.common.constants import VOLUME_SCALE
from ctrader_openapi.common.enums import ExecutionType
from ctrader_openapi.common.models import (
    AssetClass,
    AssetInfo,
    Bar,
    CashFlowEntry,
    ConversionSymbol,
    CtidProfile,
    DealEntry,
    DepthQuote,
    DynamicLeverageInfo,
    ExecutionEvent,
    MarginCallThreshold,
    OrderEntry,
    SpotTick,
    StreamEvent,
    SymbolCategory,
    SymbolInfo,
)
from ctrader_openapi.common.utils import api_volume_to_lots
from ctrader_openapi.storage.tick_store import TickStore

logger = logging.getLogger(__name__)


class MultiAccountConnection:
    """One connection shared by every authorized account in one environment."""

    _orchestrator: ConnectionOrchestrator
    _protocol: CTraderProtocolClient

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        use_live: bool,
        event_bus: AsyncEventBus,
        transport_type: str = "tcp",
        risk_config: RiskConfig | None = None,
        tick_store: TickStore | None = None,
        features: dict[str, bool] | None = None,
    ):
        from ctrader_openapi.features import normalize_features

        self._client_id = client_id
        self._client_secret = client_secret
        self._use_live = use_live
        self._event_bus = event_bus
        self._transport_type = transport_type
        self._features = normalize_features(features)

        from ctrader_openapi.client.risk import RiskConfig as _RiskConfig

        self._accounts: dict[int, dict[str, Any]] = {}
        self._account_state = AccountStateManager()
        self._risk_config = risk_config or _RiskConfig()
        # Risk and execution managers are created lazily when the trading
        # feature is used, but we keep the RiskConfig available for callers
        # that want to inspect defaults without enabling trading.
        self._risk_manager: RiskManager | None = None
        self._execution: ExecutionManager | None = None
        self._metrics = ClientMetrics()
        self._symbol_cache: dict[int, dict[int, SymbolInfo]] = defaultdict(dict)
        self._spot_subscriptions: dict[int, set[int]] = defaultdict(set)

        self._orchestrator = ConnectionOrchestrator(
            client_id,
            client_secret,
            use_live,
            transport_type,
            on_reconnect=self._after_reconnect,
            on_disconnect=lambda: self._orchestrator.protocol.cancel_pending(),  # noqa: PLW0108
            tick_store=tick_store,
            features=self._features,
        )
        self._protocol = self._orchestrator.protocol

        if self._orchestrator.market_data is not None:
            self._orchestrator.market_data._emit = self._emit_market_event
        self._register_handlers()

    # ── Properties ─────────────────────────────────────────────────────────────

    @property
    def environment(self) -> str:
        return _env_name(self._use_live)

    @property
    def features(self) -> dict[str, bool]:
        return dict(self._features)

    @property
    def is_connected(self) -> bool:
        return self._orchestrator.is_connected

    @property
    def protocol(self) -> CTraderProtocolClient:
        return self._orchestrator.protocol

    @property
    def market_data(self) -> MarketDataManager:
        """Market-data manager; only available when the feature is enabled."""
        if not self._features.get("market_data"):
            from ctrader_openapi.common.exceptions import FeatureNotAvailable

            raise FeatureNotAvailable(
                "Market-data features are disabled. "
                "Install with: pip install ctrader-openapi[market-data]"
            )
        return cast(MarketDataManager, self._orchestrator.market_data)

    @property
    def execution(self) -> ExecutionManager:
        """Execution manager; only available when the trading feature is enabled."""
        if not self._features.get("trading"):
            from ctrader_openapi.common.exceptions import FeatureNotAvailable

            raise FeatureNotAvailable(
                "Trading features are disabled. "
                "Install with: pip install ctrader-openapi[trading]"
            )
        if self._execution is None:
            from ctrader_openapi.client.execution import ExecutionManager as _ExecutionManager

            self._execution = _ExecutionManager(
                self._protocol,
                self._orchestrator.market_data,
                risk_manager=self.risk_manager,
            )
        return self._execution

    @property
    def accounts(self) -> set[int]:
        return set(self._accounts.keys())

    @property
    def account_state(self) -> AccountStateManager:
        return self._account_state

    @property
    def risk_config(self) -> RiskConfig:
        return self._risk_config

    @property
    def risk_manager(self) -> RiskManager:
        """Lazy-create the risk manager when trading is enabled."""
        if self._risk_manager is None:
            from ctrader_openapi.client.risk import RiskManager as _RiskManager

            self._risk_manager = _RiskManager(self._risk_config)
        return self._risk_manager

    @property
    def metrics(self) -> ClientMetrics:
        return self._metrics

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    async def connect(self) -> None:
        """Open transport, authenticate app, and authorize all known accounts."""
        await self._orchestrator.connect()
        await self._protocol.authenticate_app()
        logger.info(
            "[%s] Application authenticated on shared connection",
            self.environment,
        )
        for account_id in list(self._accounts.keys()):
            await self._authorize_account(account_id)
        for account_id, symbol_ids in self._spot_subscriptions.items():
            if symbol_ids:
                await self._subscribe_spots(account_id, list(symbol_ids))

    async def disconnect(self) -> None:
        """Close the connection cleanly."""
        await self._orchestrator.disconnect()
        logger.info("[%s] Connection closed", self.environment)

    async def add_account(
        self,
        account_id: int,
        access_token: str,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Register an account and authorize it if the connection is active."""
        self._accounts[account_id] = {
            "access_token": access_token,
            "metadata": metadata or {},
        }
        if self.is_connected:
            return await self._authorize_account(account_id)
        return False

    async def remove_account(self, account_id: int) -> None:
        """Remove an account and clean up its subscriptions."""
        self._accounts.pop(account_id, None)
        self._spot_subscriptions.pop(account_id, None)
        self._symbol_cache.pop(account_id, None)
        self._account_state.remove(account_id)
        if self.is_connected:
            try:
                await self._protocol.logout_account(account_id)
            except Exception as exc:
                logger.debug("Logout for account %d failed: %s", account_id, exc)

    async def sync_refreshed_token(
        self, account_id: int, new_access_token: str
    ) -> None:
        """Update the in-memory access token for an account after a refresh.

        Without this, a token refresh updates the on-disk store but the
        in-flight ``_accounts`` dict still holds the stale token.  On the
        next reconnect the stale token is replayed and auth fails silently.
        """
        record = self._accounts.get(account_id)
        if not record:
            logger.warning(
                "[%s] sync_refreshed_token: account %d not registered",
                self.environment, account_id,
            )
            return
        record["access_token"] = new_access_token
        record.pop("_auth_status", None)
        record.pop("_auth_error", None)
        logger.info(
            "[%s] Token synced for account %d", self.environment, account_id
        )

    # ── Subscriptions ──────────────────────────────────────────────────────────

    async def subscribe_spots(
        self, account_id: int, symbol_ids: list[int]
    ) -> None:
        """Subscribe to spot quotes for an account."""
        new_ids = [
            s for s in symbol_ids if s not in self._spot_subscriptions[account_id]
        ]
        if not new_ids:
            return
        self._spot_subscriptions[account_id].update(new_ids)
        if self.is_connected:
            await self._subscribe_spots(account_id, new_ids)
            await self._load_symbol_details(account_id, new_ids)

    async def subscribe_live_bars(
        self, account_id: int, symbol_id: int, period: str
    ) -> None:
        await self.market_data.subscribe_live_bars(account_id, symbol_id, period)

    async def subscribe_depth(
        self, account_id: int, symbol_ids: list[int]
    ) -> None:
        await self.market_data.subscribe_depth(account_id, symbol_ids)

    async def get_asset_list(self, account_id: int) -> list[AssetInfo]:
        return await self.market_data.get_asset_list(account_id)

    async def get_asset_class_list(self, account_id: int) -> list[AssetClass]:
        return await self.market_data.get_asset_class_list(account_id)

    async def get_symbol_category_list(self, account_id: int) -> list[SymbolCategory]:
        return await self.market_data.get_symbol_category_list(account_id)

    async def get_symbols_for_conversion(
        self, account_id: int, first_asset_id: int, last_asset_id: int
    ) -> list[ConversionSymbol]:
        return await self.market_data.get_symbols_for_conversion(
            account_id, first_asset_id, last_asset_id
        )

    # ── Trading ────────────────────────────────────────────────────────────────

    async def send_order(
        self,
        account_id: int,
        symbol_id: int,
        trade_side: str,
        volume_lots: float,
        order_type: str = "MARKET",
        limit_price: float | None = None,
        stop_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        client_order_id: str | None = None,
        time_in_force: str | None = None,
        label: str | None = None,
        comment: str | None = None,
    ) -> Any:
        """Place a new order on an account."""
        from ctrader_openapi.common.models import OrderRequest  # noqa: PLC0415

        req = OrderRequest(
            account_id=account_id,
            symbol_id=symbol_id,
            order_type=order_type,
            trade_side=trade_side,
            volume_lots=volume_lots,
            limit_price=limit_price,
            stop_price=stop_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            client_order_id=client_order_id,
            time_in_force=time_in_force,
            label=label,
            comment=comment,
        )
        return await self.execution.submit(req)

    async def get_cash_flow_history(
        self, account_id: int, from_timestamp: int, to_timestamp: int
    ) -> list[CashFlowEntry]:
        return await self.execution.get_cash_flow_history(
            account_id, from_timestamp, to_timestamp
        )

    async def get_deal_list_by_position_id(
        self, account_id: int, position_id: int
    ) -> list[DealEntry]:
        return await self.execution.get_deal_list_by_position_id(
            account_id, position_id
        )

    async def get_order_list_by_position_id(
        self, account_id: int, position_id: int
    ) -> list[OrderEntry]:
        return await self.execution.get_order_list_by_position_id(
            account_id, position_id
        )

    async def get_deal_offset_list(self, account_id: int, deal_id: int) -> list[DealEntry]:
        return await self.execution.get_deal_offset_list(account_id, deal_id)

    async def get_margin_call_list(self, account_id: int) -> list[MarginCallThreshold]:
        return await self.execution.get_margin_call_list(account_id)

    async def update_margin_call(self, account_id: int, margin_call: Any) -> list[MarginCallThreshold]:
        return await self.execution.update_margin_call(account_id, margin_call)

    async def get_dynamic_leverage_by_id(
        self, account_id: int, leverage_id: int
    ) -> DynamicLeverageInfo:
        return await self.execution.get_dynamic_leverage_by_id(
            account_id, leverage_id
        )

    async def get_ctid_profile_by_token(self, access_token: str) -> CtidProfile | None:
        return await self.execution.get_ctid_profile_by_token(access_token)

    # ── Symbol metadata helpers ────────────────────────────────────────────────

    def get_symbol_info(self, account_id: int, symbol_id: int) -> SymbolInfo | None:
        return self._symbol_cache.get(account_id, {}).get(symbol_id)

    async def _load_symbols(self, account_id: int) -> None:
        if not self._features.get("market_data") or self._orchestrator.market_data is None:
            return
        ids = await self._orchestrator.market_data.load_symbols(account_id)
        for sid in ids:
            info = self._orchestrator.market_data.get_symbol(sid)
            if info:
                self._symbol_cache[account_id][sid] = info

    async def _load_symbol_details(
        self, account_id: int, symbol_ids: list[int]
    ) -> None:
        if not self._features.get("market_data") or self._orchestrator.market_data is None:
            return
        await self._orchestrator.market_data.enrich_symbols(symbol_ids, account_id)
        for sid in symbol_ids:
            info = self._orchestrator.market_data.get_symbol(sid)
            if info:
                self._symbol_cache[account_id][sid] = info

    # ── Internal auth / reconnect ──────────────────────────────────────────────

    async def _authorize_account(self, account_id: int) -> bool:
        """Authorize a trading account on the shared TCP connection.

        Uses the cTrader Open API access_token stored in the account record
        (from ``https://openapi.ctrader.com/apps/token``) via
        ``ProtoOAAccountAuthReq``.  On success, loads symbols and reconciles
        positions.
        """
        record = self._accounts.get(account_id)
        if not record:
            return False
        if record.get("_auth_status") == "failed":
            return False
        try:
            await self._protocol.authorize_account(
                account_id, record["access_token"]
            )
            await self._load_symbols(account_id)
            await self._reconcile_account(account_id)
            record["_auth_status"] = "authorized"
            await self._emit(
                "ACCOUNT_AUTH",
                account_id,
                {"status": "authorized", "connected": True},
            )
            return True
        except Exception as exc:
            logger.warning(
                "[%s] Account %d authorization failed: %s",
                self.environment,
                account_id,
                exc,
            )
            # Remove the account so that callers (e.g. the server's
            # _ensure_accounts_added) will retry with a fresh token on
            # the next request rather than believing it is already added.
            self._accounts.pop(account_id, None)
            await self._emit(
                "ACCOUNT_AUTH",
                account_id,
                {"status": "failed", "error": str(exc)},
            )
            return False

    async def _reconcile_account(self, account_id: int) -> None:
        """Reconcile positions and orders for an account after auth."""
        try:
            res = await self._protocol.reconcile(account_id)
            symbol_lookup = self._symbol_cache.get(account_id, {})
            self._account_state.reconcile(account_id, res, symbol_lookup)
        except Exception:
            logger.exception(
                "[%s] Reconcile failed for account %d", self.environment, account_id
            )

    async def _after_reconnect(self) -> None:
        """Re-auth app and every account after a transport-level reconnect.

        Replays **all** active subscriptions (spots, bars, depth) for every
        authorized account, not just spots.
        """
        logger.info("[%s] Reconnecting shared connection...", self.environment)
        self._protocol.cancel_pending()
        try:
            await self._protocol.authenticate_app()
            for account_id in list(self._accounts.keys()):
                await self._authorize_account(account_id)
                if self._features.get("market_data") and self._orchestrator.market_data is not None:
                    await self._orchestrator.market_data.replay_subscriptions(account_id)
        except Exception as exc:
            logger.warning("[%s] Reconnect handler failed: %s", self.environment, exc)

    async def _subscribe_spots(
        self, account_id: int, symbol_ids: list[int]
    ) -> None:
        if not self._features.get("market_data") or self._orchestrator.market_data is None:
            return
        try:
            await self._orchestrator.market_data.subscribe_spots(account_id, symbol_ids)
        except Exception as exc:
            logger.warning(
                "[%s][%s] Spot subscription failed: %s",
                self.environment,
                account_id,
                exc,
            )

    # ── Frame / event dispatch ─────────────────────────────────────────────────

    # ── Event emission to framework bus ────────────────────────────────────────

    async def _emit_market_event(self, event: Any, account_id: int = 0) -> None:
        """Bridge market data events into StreamEvents."""
        if isinstance(event, SpotTick):
            await self._emit(
                "SPOT",
                event.account_id or account_id,
                {
                    "symbolId": event.symbol_id,
                    "symbolName": event.symbol_name,
                    "bid": event.bid,
                    "ask": event.ask,
                    "timestamp": event.timestamp_ms,
                },
            )
        elif isinstance(event, Bar):
            await self._emit(
                "BAR",
                event.account_id or account_id,
                {
                    "symbolId": event.symbol_id,
                    "symbolName": event.symbol_name,
                    "period": event.period,
                    "open": event.open,
                    "high": event.high,
                    "low": event.low,
                    "close": event.close,
                    "volume": event.volume,
                    "timestamp": event.timestamp_ms,
                },
            )
        elif isinstance(event, DepthQuote):
            await self._emit(
                "DEPTH",
                event.account_id or account_id,
                {
                    "quoteId": event.quote_id,
                    "symbolId": event.symbol_id,
                    "type": event.type,
                    "price": event.price,
                    "size": event.size,
                },
            )
        # Dictionary depth deletes are emitted as-is.
        elif isinstance(event, dict):
            await self._emit(
                event.get("type", "DEPTH"),
                event.get("account_id", account_id),
                event,
            )

    async def _emit(
        self, event_type: str, account_id: int, payload: dict[str, Any]
    ) -> None:
        event = StreamEvent(
            event_type=event_type,
            environment=self.environment,
            account_id=account_id,
            payload=payload,
            timestamp=time.time(),
        )
        try:
            await self._event_bus.publish(event)
        except Exception:
            logger.exception("Event bus publish failed")

    # ── Protocol event handlers ────────────────────────────────────────────────

    def _register_handlers(self) -> None:
        from ctrader_openapi.client.messages import (  # noqa: PLC0415
            ProtoOAAccountDisconnectEvent,
            ProtoOAAccountsTokenInvalidatedEvent,
            ProtoOAClientDisconnectEvent,
            ProtoOADepthEvent,
            ProtoOAExecutionEvent,
            ProtoOAMarginCallTriggerEvent,
            ProtoOAMarginCallUpdateEvent,
            ProtoOAMarginChangedEvent,
            ProtoOAOrderErrorEvent,
            ProtoOASpotEvent,
            ProtoOASymbolChangedEvent,
            ProtoOATraderUpdatedEvent,
            ProtoOATrailingSLChangedEvent,
        )

        self._protocol.subscribe(
            ProtoOAExecutionEvent().payloadType, self._on_execution_event
        )
        self._protocol.subscribe(
            ProtoOAOrderErrorEvent().payloadType, self._on_order_error_event
        )
        self._protocol.subscribe(
            ProtoOATraderUpdatedEvent().payloadType, self._on_trader_updated_event
        )
        self._protocol.subscribe(
            ProtoOAMarginChangedEvent().payloadType, self._on_margin_changed_event
        )
        self._protocol.subscribe(
            ProtoOAAccountDisconnectEvent().payloadType, self._on_account_disconnect
        )
        self._protocol.subscribe(
            ProtoOAAccountsTokenInvalidatedEvent().payloadType,
            self._on_token_invalidated,
        )
        self._protocol.subscribe(
            ProtoOAClientDisconnectEvent().payloadType,
            self._on_client_disconnect,
        )
        self._protocol.subscribe(
            ProtoOATrailingSLChangedEvent().payloadType,
            self._on_trailing_sl_changed,
        )
        self._protocol.subscribe(
            ProtoOAMarginCallTriggerEvent().payloadType,
            self._on_margin_call_trigger,
        )
        self._protocol.subscribe(
            ProtoOAMarginCallUpdateEvent().payloadType,
            self._on_margin_call_update,
        )
        # Market-data handlers are wired here because MarketDataManager is
        # created with auto_subscribe=False in this orchestrator.
        if self._features.get("market_data") and self._orchestrator.market_data is not None:
            md = self._orchestrator.market_data
            self._protocol.subscribe(
                ProtoOASpotEvent().payloadType, md._on_spot_event
            )
            self._protocol.subscribe(
                ProtoOADepthEvent().payloadType, md._on_depth_event
            )
            self._protocol.subscribe(
                ProtoOASymbolChangedEvent().payloadType, md._on_symbol_changed
            )

    async def _on_execution_event(self, msg: Any) -> None:  # noqa: PLR0912, PLR0915
        account_id = msg.ctidTraderAccountId
        info = self._symbol_cache.get(account_id, {})
        order = msg.order if msg.HasField("order") else None
        position = msg.position if msg.HasField("position") else None
        deal = msg.deal if msg.HasField("deal") else None

        symbol_id = _symbol_id_from(order) or _symbol_id_from(position) or _symbol_id_from(deal)

        sym_info = info.get(symbol_id) if symbol_id is not None else None
        symbol_name = sym_info.name if sym_info else str(symbol_id) if symbol_id else None
        lot_size = sym_info.lot_size if sym_info else 100_000

        exec_type = ExecutionType.from_value(msg.executionType)
        payload: dict[str, Any] = {
            "executionType": exec_type.value,
            "isServerEvent": msg.isServerEvent,
        }
        if symbol_id is not None:
            payload["symbolId"] = symbol_id
            payload["symbolName"] = symbol_name

        side = _side_from(order) or _side_from(position) or _side_from(deal)
        order_type: str | None = None
        if order is not None:
            order_type = _order_type_value(getattr(order, "orderType", None))

        volume_lots: float = 0.0

        # ── ORDER (double price fields, NOT relative uint64) ──────────────────
        if order is not None:
            raw_sl = getattr(order, "stopLoss", 0)
            raw_tp = getattr(order, "takeProfit", 0)
            raw_vol = _volume_from(order)
            payload["orderId"] = getattr(order, "orderId", None)
            volume_lots = api_volume_to_lots(raw_vol, lot_size)
            payload["volume"] = raw_vol / VOLUME_SCALE
            payload["volumeLots"] = volume_lots

            # These are double fields — pass through as-is.
            limit_price = getattr(order, "limitPrice", 0)
            stop_price = getattr(order, "stopPrice", 0)
            execution_price = getattr(order, "executionPrice", 0)
            if limit_price:
                payload["limitPrice"] = limit_price
            if stop_price:
                payload["stopPrice"] = stop_price
            if execution_price:
                payload["executionPrice"] = execution_price
            if raw_sl:
                payload["stopLoss"] = raw_sl
            if raw_tp:
                payload["takeProfit"] = raw_tp

            payload["side"] = side
            payload["orderType"] = order_type

        # ── POSITION (price / sl / tp are double) ─────────────────────────────
        if position is not None:
            payload["positionId"] = getattr(position, "positionId", None)
            pos_price = getattr(position, "price", 0)
            pos_sl = getattr(position, "stopLoss", 0)
            pos_tp = getattr(position, "takeProfit", 0)
            if pos_price:
                payload["positionPrice"] = pos_price
            if pos_sl:
                payload["positionStopLoss"] = pos_sl
            if pos_tp:
                payload["positionTakeProfit"] = pos_tp

            td = getattr(position, "tradeData", None)
            if td:
                payload["positionVolumeLots"] = api_volume_to_lots(
                    getattr(td, "volume", 0), lot_size
                )

        # ── DEAL (executionPrice is double) ───────────────────────────────────
        if deal is not None:
            payload["dealId"] = getattr(deal, "dealId", None)
            deal_exec_price = getattr(deal, "executionPrice", 0)
            if deal_exec_price:
                payload["dealExecutionPrice"] = deal_exec_price

        error_code = getattr(msg, "errorCode", "")
        if error_code:
            payload["errorCode"] = error_code

        await self._emit("EXECUTION", account_id, payload)

        # Publish a typed ExecutionEvent for downstream consumers.
        exec_event = ExecutionEvent(
            event_type=exec_type.value,
            account_id=account_id,
            environment=self.environment,
            order_id=payload.get("orderId"),
            position_id=payload.get("positionId"),
            deal_id=payload.get("dealId"),
            symbol_id=symbol_id,
            symbol_name=symbol_name,
            side=side,
            order_type=order_type,
            volume_lots=volume_lots,
            price=payload.get("executionPrice") or payload.get("positionPrice"),
            stop_loss=payload.get("stopLoss") or payload.get("positionStopLoss"),
            take_profit=payload.get("takeProfit") or payload.get("positionTakeProfit"),
            error_code=payload.get("errorCode"),
            is_server_event=msg.isServerEvent,
            raw=msg,
        )
        try:
            await self._event_bus.publish(exec_event)
        except Exception:
            logger.exception("ExecutionEvent publish failed")

        # Track fills for exposure.
        if exec_type in (ExecutionType.ORDER_FILLED, ExecutionType.ORDER_PARTIAL_FILL):
            order_id = payload.get("orderId")
            if order_id and side and self._features.get("trading"):
                self.execution.record_fill(order_id, symbol_id or 0, volume_lots, side)
                # Risk fill tracking removed — use RiskGate at framework level

        # Update per-account state from execution event.
        self._account_state.on_execution(
            account_id=account_id,
            event_type=exec_type.value,
            order_id=payload.get("orderId"),
            position_id=payload.get("positionId"),
            symbol_id=symbol_id,
            side=side,
            volume_lots=volume_lots,
            price=payload.get("executionPrice") or payload.get("positionPrice"),
        )

    async def _on_order_error_event(self, msg: Any) -> None:
        await self._emit(
            "ORDER_ERROR",
            msg.ctidTraderAccountId,
            {
                "errorCode": msg.errorCode,
                "orderId": msg.orderId if msg.HasField("orderId") else None,
                "positionId": msg.positionId if msg.HasField("positionId") else None,
                "description": msg.description if msg.HasField("description") else None,
            },
        )

    async def _on_trader_updated_event(self, msg: Any) -> None:
        trader = msg.trader if msg.HasField("trader") else None
        if trader is None:
            return
        money_digits = getattr(trader, "moneyDigits", 0) or 0
        divisor = _money_divisor(money_digits)
        payload: dict[str, Any] = {"moneyDigits": money_digits}
        for attr in ["balance", "equity", "margin", "freeMargin"]:
            val = getattr(trader, attr, None)
            if val is not None:
                payload[attr] = val / divisor
        await self._emit("TRADER_UPDATE", msg.ctidTraderAccountId, payload)

        self._account_state.update_financials(
            account_id=msg.ctidTraderAccountId,
            balance=payload.get("balance"),
            equity=payload.get("equity"),
            margin=payload.get("margin"),
            free_margin=payload.get("freeMargin"),
        )

    async def _on_margin_changed_event(self, msg: Any) -> None:
        money_digits = getattr(msg, "moneyDigits", 0) or 0
        divisor = _money_divisor(money_digits)
        await self._emit(
            "MARGIN",
            msg.ctidTraderAccountId,
            {
                "positionId": getattr(msg, "positionId", None),
                "usedMargin": getattr(msg, "usedMargin", 0) / divisor,
                "moneyDigits": money_digits,
            },
        )

    # ── Account lifecycle events ─────────────────────────────────────────────

    async def _on_account_disconnect(self, msg: Any) -> None:
        account_id = getattr(msg, "ctidTraderAccountId", 0)
        logger.warning(
            "[%s] Account %d disconnected by server", self.environment, account_id
        )
        await self._emit(
            "ACCOUNT_DISCONNECT",
            account_id,
            {"reason": "server_disconnect"},
        )
        # Auto-reauth if the transport is still up.
        if self.is_connected and account_id in self._accounts:
            await asyncio.sleep(1)
            await self._authorize_account(account_id)

    async def _on_token_invalidated(self, msg: Any) -> None:
        reason = getattr(msg, "reason", "")
        account_ids = list(getattr(msg, "ctidTraderAccountIds", []))
        logger.warning(
            "[%s] Token invalidated for accounts %s: %s",
            self.environment, account_ids, reason,
        )
        for account_id in account_ids:
            await self._emit(
                "TOKEN_INVALIDATED",
                account_id,
                {"reason": reason, "account_id": account_id},
            )

    async def _on_client_disconnect(self, msg: Any) -> None:
        reason = getattr(msg, "reason", "")
        logger.warning(
            "[%s] Client disconnected by server: %s", self.environment, reason
        )
        # Notify every known account that their session was terminated.
        for account_id in list(self._accounts.keys()):
            await self._emit(
                "CLIENT_DISCONNECT",
                account_id,
                {"reason": reason},
            )

    async def _on_trailing_sl_changed(self, msg: Any) -> None:
        await self._emit(
            "TRAILING_SL_CHANGED",
            msg.ctidTraderAccountId,
            {
                "positionId": getattr(msg, "positionId", None),
                "orderId": getattr(msg, "orderId", None),
                "stopPrice": getattr(msg, "stopPrice", None),
                "utcLastUpdateTimestamp": getattr(msg, "utcLastUpdateTimestamp", None),
            },
        )

    async def _on_margin_call_trigger(self, msg: Any) -> None:
        await self._emit(
            "MARGIN_CALL_TRIGGER",
            msg.ctidTraderAccountId,
            {
                "marginCall": getattr(msg, "marginCall", None),
            },
        )

    async def _on_margin_call_update(self, msg: Any) -> None:
        await self._emit(
            "MARGIN_CALL_UPDATE",
            msg.ctidTraderAccountId,
            {
                "marginCall": getattr(msg, "marginCall", None),
            },
        )


class MultiAccountSessionManager:
    """Owns the demo and live shared connections and routes calls to them."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        event_bus: AsyncEventBus | None = None,
        transport_type: str = "tcp",
        risk_config: RiskConfig | None = None,
        tick_store: TickStore | None = None,
        features: dict[str, bool] | None = None,
    ):
        from ctrader_openapi.features import normalize_features

        self._client_id = client_id
        self._client_secret = client_secret
        self._transport_type = transport_type
        self._event_bus = event_bus or AsyncEventBus()
        self._features = normalize_features(features)

        self._connections: dict[bool, MultiAccountConnection] = {
            False: MultiAccountConnection(
                client_id, client_secret, False, self._event_bus, transport_type,
                risk_config=risk_config, tick_store=tick_store,
                features=self._features,
            ),
            True: MultiAccountConnection(
                client_id, client_secret, True, self._event_bus, transport_type,
                risk_config=risk_config, tick_store=tick_store,
                features=self._features,
            ),
        }

    @property
    def event_bus(self) -> AsyncEventBus:
        return self._event_bus

    @property
    def demo(self) -> MultiAccountConnection:
        return self._connections[False]

    @property
    def live(self) -> MultiAccountConnection:
        return self._connections[True]

    def get_connection(self, is_live: bool) -> MultiAccountConnection:
        return self._connections[bool(is_live)]

    async def connect_all(self) -> None:
        """Open both environment connections in parallel."""
        await asyncio.gather(
            self._connections[False].connect(),
            self._connections[True].connect(),
            return_exceptions=True,
        )

    async def disconnect_all(self) -> None:
        """Close both environment connections."""
        await asyncio.gather(
            self._connections[False].disconnect(),
            self._connections[True].disconnect(),
            return_exceptions=True,
        )

    async def add_account(
        self,
        account_id: int,
        access_token: str,
        is_live: bool,
        metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Add and authorize an account on the correct environment."""
        return await self._connections[bool(is_live)].add_account(
            account_id, access_token, metadata
        )

    async def add_accounts(
        self, accounts: list[dict[str, Any]]
    ) -> dict[int, bool]:
        """Bulk-add accounts grouped by environment."""
        results: dict[int, bool] = {}
        for acc in accounts:
            aid = int(acc["account_id"])
            ok = await self.add_account(
                account_id=aid,
                access_token=acc["access_token"],
                is_live=bool(acc.get("is_live", False)),
                metadata=acc.get("metadata"),
            )
            results[aid] = ok
        return results

    async def subscribe_spots(
        self, account_id: int, symbol_ids: list[int], is_live: bool
    ) -> None:
        await self._connections[bool(is_live)].subscribe_spots(account_id, symbol_ids)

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
        """Place an order on the correct environment connection."""
        conn = self._connections[bool(is_live)]
        if not conn.is_connected:
            raise RuntimeError(f"{_env_name(is_live)} connection is not connected")
        return await conn.send_order(
            account_id, symbol_id, trade_side, volume_lots, order_type, **kwargs
        )
