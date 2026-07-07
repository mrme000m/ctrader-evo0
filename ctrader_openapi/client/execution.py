"""Order execution, position management, and rate limiting.

The cTrader Open API encodes order/position volume in hundredths of a
base-currency unit.  This module converts human-friendly lots into wire volume,
enforces per-connection rate limits, and provides helpers for SL/TP amendments,
cancellations, and partial closes.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

from ctrader_openapi.client.market import MarketDataManager
from ctrader_openapi.client.messages import (
    ProtoOAAmendOrderReq,
    ProtoOAAmendPositionSLTPReq,
    ProtoOACancelOrderReq,
    ProtoOAClosePositionReq,
    ProtoOACashFlowHistoryListReq,
    ProtoOADealListByPositionIdReq,
    ProtoOADealOffsetListReq,
    ProtoOAExpectedMarginReq,
    ProtoOAGetCtidProfileByTokenReq,
    ProtoOAGetDynamicLeverageByIDReq,
    ProtoOAGetPositionUnrealizedPnLReq,
    ProtoOAMarginCallListReq,
    ProtoOAMarginCallUpdateReq,
    ProtoOANewOrderReq,
    ProtoOAOrderListByPositionIdReq,
    ProtoOAReconcileReq,
)
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.common.constants import (
    ORDER_REQUESTS_PER_SECOND,
    PRICE_SCALE,
)
from ctrader_openapi.common.enums import OrderSide, OrderType, StopTriggerMethod, TimeInForce
from ctrader_openapi.client._protocol_helpers import _money_divisor
from ctrader_openapi.common.models import ExpectedMargin, OrderRequest, PositionUnrealizedPnL
from ctrader_openapi.common.utils import api_volume_to_lots, lots_to_api_volume

if TYPE_CHECKING:
    from ctrader_openapi.client.risk import RiskManager

logger = logging.getLogger(__name__)


@dataclass
class TokenBucket:
    """Simple async token bucket for rate limiting."""

    rate: float
    capacity: float

    def __post_init__(self) -> None:
        self._tokens = self.capacity
        self._last_refill = time.monotonic()

    async def acquire(self) -> None:
        while True:
            now = time.monotonic()
            elapsed = now - self._last_refill
            self._tokens = min(self.capacity, self._tokens + elapsed * self.rate)
            self._last_refill = now
            if self._tokens >= 1.0:
                self._tokens -= 1.0
                return
            await asyncio.sleep((1.0 - self._tokens) / self.rate)


class ExecutionManager:
    """High-level trading execution manager.

    Rate limits are split by request category so a burst of historical data
    requests cannot starve order placement:

    * Orders: conservative 7/sec (well under the ~8.3/sec algo limit).
    * Non-historical: 40/sec (conservative under the 50/sec global cap).
    * Historical: 4/sec (conservative under the 5/sec cap).
    """

    def __init__(
        self,
        protocol: CTraderProtocolClient,
        market_data: MarketDataManager | None = None,
        risk_manager: RiskManager | None = None,
    ):
        self._proto = protocol
        self._market_data = market_data
        self._risk_manager = risk_manager
        self._order_limiter = TokenBucket(rate=ORDER_REQUESTS_PER_SECOND, capacity=10.0)
        self._non_hist_limiter = TokenBucket(rate=40.0, capacity=50.0)
        self._hist_limiter = TokenBucket(rate=4.0, capacity=5.0)
        self._active_orders: dict[int, dict] = {}

    def _lot_size(self, symbol_id: int) -> int:
        if self._market_data is not None:
            info = self._market_data.get_symbol(symbol_id)
            if info and info.lot_size:
                return info.lot_size
        return 100_000

    # ── Order lifecycle ────────────────────────────────────────────────────────

    async def submit(self, req: OrderRequest) -> Any:
        """Submit a new order and return the raw protobuf response.

        Rate limiting is enforced via an internal token bucket.
        Pre-trade risk checks are run if a :class:`RiskManager` was configured.
        """
        if self._risk_manager is not None:
            self._risk_manager.check(req)
        await self._order_limiter.acquire()
        msg = self._build_new_order(req)
        result = await self._proto.send_wait(msg, client_msg_id=req.client_order_id)
        logger.info(
            "Order submitted: %s %s %.2f lots symbol=%d account=%d",
            req.trade_side,
            req.order_type,
            req.volume_lots,
            req.symbol_id,
            req.account_id,
        )
        return result

    async def cancel(self, account_id: int, order_id: int) -> Any:
        """Cancel a pending order."""
        await self._order_limiter.acquire()
        msg = ProtoOACancelOrderReq()
        msg.ctidTraderAccountId = account_id
        msg.orderId = order_id
        return await self._proto.send_wait(msg)

    async def amend_order(
        self,
        account_id: int,
        order_id: int,
        volume_lots: float | None = None,
        symbol_id: int | None = None,
        limit_price: float | None = None,
        stop_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        relative_stop_loss: float | None = None,
        relative_take_profit: float | None = None,
        expiration_timestamp: int | None = None,
    ) -> Any:
        """Amend an existing pending order.

        cTrader requires the order's existing price fields to be re-sent on
        amendment; passing only SL/TP for a LIMIT order may be rejected.
        """
        await self._order_limiter.acquire()
        msg = ProtoOAAmendOrderReq()
        msg.ctidTraderAccountId = account_id
        msg.orderId = order_id

        if volume_lots is not None:
            if symbol_id is None:
                raise ValueError(
                    "amend_order: symbol_id is required when volume_lots is provided"
                )
            ls = self._lot_size(symbol_id)
            msg.volume = lots_to_api_volume(volume_lots, ls)

        if limit_price is not None:
            msg.limitPrice = limit_price
        if stop_price is not None:
            msg.stopPrice = stop_price
        if stop_loss is not None:
            msg.stopLoss = stop_loss
        if take_profit is not None:
            msg.takeProfit = take_profit
        if relative_stop_loss is not None:
            msg.relativeStopLoss = int(round(relative_stop_loss * PRICE_SCALE))
        if relative_take_profit is not None:
            msg.relativeTakeProfit = int(round(relative_take_profit * PRICE_SCALE))
        if expiration_timestamp is not None:
            msg.expirationTimestamp = expiration_timestamp

        return await self._proto.send_wait(msg)

    async def amend_position_sltp(
        self,
        account_id: int,
        position_id: int,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        trailing_stop_loss: bool | None = None,
    ) -> Any:
        """Amend SL/TP on an open position."""
        await self._order_limiter.acquire()
        msg = ProtoOAAmendPositionSLTPReq()
        msg.ctidTraderAccountId = account_id
        msg.positionId = position_id
        if stop_loss is not None:
            msg.stopLoss = stop_loss
        if take_profit is not None:
            msg.takeProfit = take_profit
        if trailing_stop_loss is not None:
            msg.trailingStopLoss = trailing_stop_loss
        return await self._proto.send_wait(msg)

    async def close_position(
        self,
        account_id: int,
        position_id: int,
        symbol_id: int,
        volume_lots: float | None = None,
    ) -> Any:
        """Close a position, fully or partially.

        When ``volume_lots`` is omitted, the remaining position volume is
        queried via ``ProtoOAReconcileReq`` so the server receives an exact
        close volume.  Sending an oversized indicative volume causes the
        server to reject the request with ``TRADING_BAD_VOLUME``.
        """
        await self._order_limiter.acquire()

        if volume_lots is None:
            volume_lots = await self.get_position_volume_lots(
                account_id, position_id, symbol_id
            )

        msg = ProtoOAClosePositionReq()
        msg.ctidTraderAccountId = account_id
        msg.positionId = position_id
        msg.volume = lots_to_api_volume(volume_lots, self._lot_size(symbol_id))
        return await self._proto.send_wait(msg)

    async def get_position_volume_lots(
        self, account_id: int, position_id: int, symbol_id: int
    ) -> float:
        """Query the server for a position's remaining volume in lots."""
        await self._non_hist_limiter.acquire()
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = account_id
        res = await self._proto.send_wait(req)
        lot_size = self._lot_size(symbol_id)
        for pos in getattr(res, "position", []):
            if pos.positionId == position_id:
                td = getattr(pos, "tradeData", None)
                if td:
                    raw_volume = getattr(td, "volume", 0)
                    return api_volume_to_lots(raw_volume, lot_size)
        raise ValueError(f"Position {position_id} not found on server")

    # ── Account / position queries ─────────────────────────────────────────────

    async def get_expected_margin(
        self,
        account_id: int,
        symbol_id: int,
        volume_lots: float,
    ) -> list[ExpectedMargin]:
        """Calculate expected margin for a potential order."""
        await self._non_hist_limiter.acquire()
        msg = ProtoOAExpectedMarginReq()
        msg.ctidTraderAccountId = account_id
        msg.symbolId = symbol_id
        msg.volume.extend([lots_to_api_volume(volume_lots, self._lot_size(symbol_id))])
        res = await self._proto.send_wait(msg)
        divisor = _money_divisor(getattr(res, "moneyDigits", 0))
        return [
            ExpectedMargin(
                volume=m.volume,
                buy_margin=m.buyMargin / divisor,
                sell_margin=m.sellMargin / divisor,
            )
            for m in getattr(res, "margin", [])
        ]

    async def get_unrealized_pnl(self, account_id: int) -> list[PositionUnrealizedPnL]:
        await self._non_hist_limiter.acquire()
        msg = ProtoOAGetPositionUnrealizedPnLReq()
        msg.ctidTraderAccountId = account_id
        res = await self._proto.send_wait(msg)
        divisor = _money_divisor(getattr(res, "moneyDigits", 0))
        return [
            PositionUnrealizedPnL(
                position_id=p.positionId,
                gross_pnl=getattr(p, "grossUnrealizedPnL", 0) / divisor,
                net_pnl=getattr(p, "netUnrealizedPnL", 0) / divisor,
            )
            for p in getattr(res, "positionUnrealizedPnL", [])
        ]

    async def get_cash_flow_history(
        self, account_id: int, from_timestamp: int, to_timestamp: int
    ) -> Any:
        """Fetch deposit/withdrawal history for a date range.

        Parameters
        ----------
        account_id:
            The cTID trader account ID.
        from_timestamp:
            Unix timestamp (ms) start of range.
        to_timestamp:
            Unix timestamp (ms) end of range. Max range is 1 week
            (``to_timestamp - from_timestamp <= 604800000``).
        """
        await self._hist_limiter.acquire()
        msg = ProtoOACashFlowHistoryListReq()
        msg.ctidTraderAccountId = account_id
        msg.fromTimestamp = from_timestamp
        msg.toTimestamp = to_timestamp
        return await self._proto.send_wait(msg)

    async def get_deal_list_by_position_id(
        self, account_id: int, position_id: int
    ) -> Any:
        """Fetch all deals associated with a specific position."""
        await self._hist_limiter.acquire()
        msg = ProtoOADealListByPositionIdReq()
        msg.ctidTraderAccountId = account_id
        msg.positionId = position_id
        return await self._proto.send_wait(msg)

    async def get_order_list_by_position_id(
        self, account_id: int, position_id: int
    ) -> Any:
        """Fetch all orders associated with a specific position."""
        await self._non_hist_limiter.acquire()
        msg = ProtoOAOrderListByPositionIdReq()
        msg.ctidTraderAccountId = account_id
        msg.positionId = position_id
        return await self._proto.send_wait(msg)

    async def get_deal_offset_list(
        self, account_id: int, deal_id: int
    ) -> Any:
        """Fetch deals that offset (and are offset by) a specific deal."""
        await self._hist_limiter.acquire()
        msg = ProtoOADealOffsetListReq()
        msg.ctidTraderAccountId = account_id
        msg.dealId = deal_id
        return await self._proto.send_wait(msg)

    async def get_margin_call_list(self, account_id: int) -> Any:
        """Fetch current margin-call thresholds for the account."""
        await self._non_hist_limiter.acquire()
        msg = ProtoOAMarginCallListReq()
        msg.ctidTraderAccountId = account_id
        return await self._proto.send_wait(msg)

    async def update_margin_call(
        self, account_id: int, margin_call: Any
    ) -> Any:
        """Update a margin-call threshold for the account.

        Parameters
        ----------
        account_id:
            The cTID trader account ID.
        margin_call:
            A ``ProtoOAMarginCall`` protobuf object (or any object with
            ``marginCallType`` and ``marginLevelThreshold`` attributes).
        """
        await self._non_hist_limiter.acquire()
        msg = ProtoOAMarginCallUpdateReq()
        msg.ctidTraderAccountId = account_id
        # margin_call is a protobuf message; copy it field-by-field or assign directly.
        msg.marginCall.CopyFrom(margin_call)
        return await self._proto.send_wait(msg)

    async def get_dynamic_leverage_by_id(
        self, account_id: int, leverage_id: int
    ) -> Any:
        """Fetch dynamic leverage configuration by its ID."""
        await self._non_hist_limiter.acquire()
        msg = ProtoOAGetDynamicLeverageByIDReq()
        msg.ctidTraderAccountId = account_id
        msg.leverageId = leverage_id
        return await self._proto.send_wait(msg)

    async def get_ctid_profile_by_token(self, access_token: str) -> Any:
        """Fetch cTID profile via protobuf over TCP (NOT Spotware REST).

        Uses ``ProtoOAGetCtidProfileByTokenReq`` on the established TCP
        connection.  The access_token is a cTrader Open API token.
        For REST-based profile lookup during OAuth, see
        :meth:`ctrader_openapi.server.oauth_controller.OAuthController.fetch_profile`.
        """
        await self._non_hist_limiter.acquire()
        msg = ProtoOAGetCtidProfileByTokenReq()
        msg.accessToken = access_token
        return await self._proto.send_wait(msg)

    # ── Order builders ─────────────────────────────────────────────────────────

    def _build_new_order(self, req: OrderRequest) -> Any:
        msg = ProtoOANewOrderReq()

        msg.ctidTraderAccountId = req.account_id
        msg.symbolId = req.symbol_id
        msg.orderType = OrderType(req.order_type).to_proto()
        msg.tradeSide = OrderSide(req.trade_side).to_proto()
        msg.volume = lots_to_api_volume(req.volume_lots, self._lot_size(req.symbol_id))

        if req.limit_price is not None:
            msg.limitPrice = req.limit_price
        if req.stop_price is not None:
            msg.stopPrice = req.stop_price
        if req.stop_loss is not None:
            msg.stopLoss = req.stop_loss
        if req.take_profit is not None:
            msg.takeProfit = req.take_profit
        if req.relative_stop_loss is not None:
            msg.relativeStopLoss = int(round(req.relative_stop_loss * PRICE_SCALE))
        if req.relative_take_profit is not None:
            msg.relativeTakeProfit = int(round(req.relative_take_profit * PRICE_SCALE))

        tif = TimeInForce.resolve(req.time_in_force)
        if req.order_type == "MARKET" and req.time_in_force is None:
            tif = TimeInForce.IOC
        msg.timeInForce = tif.to_proto()

        if req.client_order_id is not None:
            msg.clientOrderId = req.client_order_id
        if req.label is not None:
            msg.label = req.label
        if req.comment is not None:
            msg.comment = req.comment
        if req.expiration_timestamp is not None:
            msg.expirationTimestamp = req.expiration_timestamp
        if req.position_id is not None:
            msg.positionId = req.position_id
        if req.slippage_in_points is not None:
            msg.slippageInPoints = req.slippage_in_points
        if req.base_slippage_price is not None:
            msg.baseSlippagePrice = req.base_slippage_price
        if req.guaranteed_stop_loss is not None:
            msg.guaranteedStopLoss = req.guaranteed_stop_loss
        if req.trailing_stop_loss is not None:
            msg.trailingStopLoss = req.trailing_stop_loss
        if req.stop_trigger_method is not None:
            try:
                msg.stopTriggerMethod = StopTriggerMethod(req.stop_trigger_method.upper()).to_proto()
            except Exception:
                logger.warning("Unknown stopTriggerMethod: %s", req.stop_trigger_method)

        return msg

    # ── Fill tracking ──────────────────────────────────────────────────────────

    def record_fill(self, order_id: int, symbol_id: int, lots: float, side: str) -> None:
        self._active_orders[order_id] = {
            "symbol_id": symbol_id,
            "lots": lots,
            "side": side,
        }

    def record_close(self, order_id: int) -> None:
        self._active_orders.pop(order_id, None)
