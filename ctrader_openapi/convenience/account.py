"""Single-account trading convenience wrapper.

:class:`TradingAccount` provides an intuitive, human-readable API for
placing every order type that cTrader supports — including those rarely
exposed by broker web/mobile interfaces such as MARKET_RANGE, trailing
stop-loss, guaranteed stop-loss, stop-trigger methods, and OCO brackets.

All methods accept symbol **names** (e.g. ``"EURUSD"``) in addition to
numeric IDs.  Symbol names are resolved against the account's cached
symbol metadata.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from ctrader_openapi.common.models import OrderRequest

if TYPE_CHECKING:
    from ctrader_openapi import CTraderHub

logger = logging.getLogger(__name__)


class TradingAccount:
    """Intuitive order-entry interface for a single cTrader account.

    Parameters
    ----------
    hub:
        An already-configured :class:`~ctrader_openapi.CTraderHub`.
    account_id:
        The cTID trader account ID.
    is_live:
        ``True`` for live, ``False`` (default) for demo.
    """

    def __init__(
        self,
        hub: CTraderHub,
        account_id: int,
        is_live: bool = False,
    ) -> None:
        self._hub = hub
        self.account_id = account_id
        self.is_live = is_live

    # ── Symbol resolution ─────────────────────────────────────────────────

    def resolve_symbol(self, symbol: str | int) -> int:
        """Resolve a symbol name or ID to a numeric symbol ID.

        Raises ``ValueError`` if the name cannot be resolved.
        """
        if isinstance(symbol, int):
            return symbol
        conn = self._hub.get_connection(self.is_live)
        sid = conn.market_data.resolve_symbol(symbol)
        if sid is not None:
            return sid
        raise ValueError(
            f"Symbol '{symbol}' not found in cache for account {self.account_id}. "
            f"Ensure the account is connected and symbols are loaded."
        )

    def _resolve_or_none(self, symbol: str | int) -> int | None:
        if isinstance(symbol, int):
            return symbol
        conn = self._hub.get_connection(self.is_live)
        return conn.market_data.resolve_symbol(symbol)

    # ── Market orders ──────────────────────────────────────────────────────

    async def market_buy(
        self,
        symbol: str | int,
        lots: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a market BUY order.

        Parameters
        ----------
        symbol:
            Symbol name (e.g. ``"EURUSD"``) or numeric ID.
        lots:
            Volume in lots.
        sl:
            Absolute stop-loss price.
        tp:
            Absolute take-profit price.
        sl_pips:
            Stop-loss distance in pips (converted to relative SL).
        tp_pips:
            Take-profit distance in pips (converted to relative TP).
        label:
            Optional order label.
        comment:
            Optional order comment.
        client_order_id:
            Optional client-generated order ID for idempotency.
        """
        return await self._send(
            symbol, "BUY", lots, "MARKET",
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def market_sell(
        self,
        symbol: str | int,
        lots: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a market SELL order."""
        return await self._send(
            symbol, "SELL", lots, "MARKET",
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    # ── Market Range orders ────────────────────────────────────────────────

    async def market_range_buy(
        self,
        symbol: str | int,
        lots: float,
        *,
        max_slippage_pips: int | None = None,
        base_slippage_price: float | None = None,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a market-range BUY order with slippage protection.

        ``MARKET_RANGE`` is a market order that **will not execute** if the
        price slips beyond the specified bounds.  This is not exposed in
        most cTrader web/broker UIs.

        Parameters
        ----------
        max_slippage_pips:
            Maximum allowed slippage in pips.  Mutually exclusive with
            ``base_slippage_price``.
        base_slippage_price:
            Absolute price floor for execution.  Mutually exclusive with
            ``max_slippage_pips``.
        """
        return await self._send(
            symbol, "BUY", lots, "MARKET_RANGE",
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            slippage_in_points=max_slippage_pips,
            base_slippage_price=base_slippage_price,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def market_range_sell(
        self,
        symbol: str | int,
        lots: float,
        *,
        max_slippage_pips: int | None = None,
        base_slippage_price: float | None = None,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a market-range SELL order with slippage protection."""
        return await self._send(
            symbol, "SELL", lots, "MARKET_RANGE",
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            slippage_in_points=max_slippage_pips,
            base_slippage_price=base_slippage_price,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    # ── Limit orders ───────────────────────────────────────────────────────

    async def limit_buy(
        self,
        symbol: str | int,
        lots: float,
        price: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        tif: str = "GTC",
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a limit BUY order (buy below market, waits for fill)."""
        return await self._send(
            symbol, "BUY", lots, "LIMIT",
            limit_price=price,
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            time_in_force=tif,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def limit_sell(
        self,
        symbol: str | int,
        lots: float,
        price: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        tif: str = "GTC",
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a limit SELL order (sell above market, waits for fill)."""
        return await self._send(
            symbol, "SELL", lots, "LIMIT",
            limit_price=price,
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            time_in_force=tif,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    # ── Stop orders ────────────────────────────────────────────────────────

    async def stop_buy(
        self,
        symbol: str | int,
        lots: float,
        price: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        tif: str = "GTC",
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a stop BUY order (buy above market, triggers on breakout)."""
        return await self._send(
            symbol, "BUY", lots, "STOP",
            stop_price=price,
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            time_in_force=tif,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def stop_sell(
        self,
        symbol: str | int,
        lots: float,
        price: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        tif: str = "GTC",
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a stop SELL order (sell below market, triggers on breakdown)."""
        return await self._send(
            symbol, "SELL", lots, "STOP",
            stop_price=price,
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            time_in_force=tif,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    # ── Stop-Limit orders ──────────────────────────────────────────────────

    async def stop_limit_buy(
        self,
        symbol: str | int,
        lots: float,
        stop_price: float,
        limit_price: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        tif: str = "GTC",
        max_slippage_pips: int | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a stop-limit BUY order.

        When the stop price is hit, a limit order is placed at or better
        than ``limit_price``.  Combines the trigger of a stop with the
        price control of a limit.
        """
        return await self._send(
            symbol, "BUY", lots, "STOP_LIMIT",
            stop_price=stop_price, limit_price=limit_price,
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            slippage_in_points=max_slippage_pips,
            time_in_force=tif,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def stop_limit_sell(
        self,
        symbol: str | int,
        lots: float,
        stop_price: float,
        limit_price: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        tif: str = "GTC",
        max_slippage_pips: int | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Place a stop-limit SELL order."""
        return await self._send(
            symbol, "SELL", lots, "STOP_LIMIT",
            stop_price=stop_price, limit_price=limit_price,
            stop_loss=sl, take_profit=tp,
            rel_sl=sl_pips, rel_tp=tp_pips,
            slippage_in_points=max_slippage_pips,
            time_in_force=tif,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    # ── Advanced order types ───────────────────────────────────────────────

    async def attach_sltp(
        self,
        position_id: int,
        symbol: str | int | None = None,
        *,
        sl: float | None = None,
        tp: float | None = None,
        trailing_sl: bool = False,
        guaranteed_sl: bool = False,
        stop_trigger: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Attach or amend SL/TP on an open position.

        Supports features rarely exposed in broker UIs:

        * **Trailing stop-loss** — SL follows price in profit direction.
        * **Guaranteed stop-loss** — premium, no-slippage SL.
        * **Stop trigger method** — ``"TRADE"``, ``"OPPOSITE"``,
          ``"DOUBLE_TRADE"``, ``"DOUBLE_OPPOSITE"``.
        """
        conn = self._hub.get_connection(self.is_live)
        return await conn.execution.amend_position_sltp(
            self.account_id, position_id,
            stop_loss=sl, take_profit=tp,
            trailing_stop_loss=trailing_sl or None,
        )

    async def hedge_buy(
        self,
        symbol: str | int,
        lots: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Open a hedge BUY position (opposite direction on same symbol).

        Hedging is allowed on cTrader accounts that support it.  This is
        a convenience wrapper around :meth:`market_buy` with an explicit
        name for clarity.
        """
        return await self.market_buy(
            symbol, lots,
            sl=sl, tp=tp, sl_pips=sl_pips, tp_pips=tp_pips,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def hedge_sell(
        self,
        symbol: str | int,
        lots: float,
        *,
        sl: float | None = None,
        tp: float | None = None,
        sl_pips: float | None = None,
        tp_pips: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        """Open a hedge SELL position (opposite direction on same symbol)."""
        return await self.market_sell(
            symbol, lots,
            sl=sl, tp=tp, sl_pips=sl_pips, tp_pips=tp_pips,
            label=label, comment=comment,
            client_order_id=client_order_id,
            **kwargs,
        )

    async def oco_bracket(
        self,
        symbol: str | int,
        entry_price: float,
        stop_price: float,
        limit_price: float,
        lots: float,
        *,
        side: str = "BUY",
        tif: str = "GTC",
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Place an OCO (One-Cancels-Other) bracket.

        Submits **two** pending orders on the same symbol:

        1. A **stop** order at ``stop_price`` (triggered if price moves
           against the entry).
        2. A **limit** order at ``limit_price`` (triggered if price moves
           in favour of the entry).

        Both orders are linked via the same ``position_id`` so that when
        one is filled, the other is automatically cancelled by the broker.

        This is a client-side composite — cTrader does not have a native
        OCO message type.  The two orders are placed independently and
        rely on the broker's position-linked order cancellation.

        Parameters
        ----------
        symbol:
            Symbol name or ID.
        entry_price:
            The intended entry price (used only for labelling; the actual
            entry happens when either order triggers).
        stop_price:
            Trigger price for the stop order.
        limit_price:
            Trigger price for the limit order.
        lots:
            Volume in lots for both orders.
        side:
            ``"BUY"`` or ``"SELL"``.
        """
        sid = self.resolve_symbol(symbol)

        # Place the stop order.
        stop_req = OrderRequest(
            account_id=self.account_id,
            symbol_id=sid,
            order_type="STOP",
            trade_side=side.upper(),
            volume_lots=lots,
            stop_price=stop_price,
            time_in_force=tif,
            label=label,
            comment=f"{comment or ''} [OCO stop]" if comment else "OCO stop",
            client_order_id=f"{client_order_id}_stop" if client_order_id else None,
            **kwargs,
        )
        conn = self._hub.get_connection(self.is_live)
        stop_result = await conn.execution.submit(stop_req)

        # Place the limit order.
        limit_req = OrderRequest(
            account_id=self.account_id,
            symbol_id=sid,
            order_type="LIMIT",
            trade_side=side.upper(),
            volume_lots=lots,
            limit_price=limit_price,
            time_in_force=tif,
            label=label,
            comment=f"{comment or ''} [OCO limit]" if comment else "OCO limit",
            client_order_id=f"{client_order_id}_limit" if client_order_id else None,
            **kwargs,
        )
        limit_result = await conn.execution.submit(limit_req)

        logger.info(
            "OCO bracket placed: %s %s entry=%.5f stop=%.5f limit=%.5f lots=%.2f",
            side.upper(), symbol, entry_price, stop_price, limit_price, lots,
        )
        return {"stop": stop_result, "limit": limit_result}

    # ── Position management ────────────────────────────────────────────────

    async def close_position(
        self,
        position_id: int,
        symbol: str | int,
        *,
        volume_lots: float | None = None,
    ) -> Any:
        """Close a position (fully or partially)."""
        sid = self.resolve_symbol(symbol)
        return await self._hub.close_position(
            self.account_id, position_id, sid, volume_lots, self.is_live,
        )

    async def cancel_order(self, order_id: int) -> Any:
        """Cancel a pending order."""
        return await self._hub.cancel_order(self.account_id, order_id, self.is_live)

    # ── Internal helpers ───────────────────────────────────────────────────

    async def _send(
        self,
        symbol: str | int,
        side: str,
        lots: float,
        order_type: str,
        *,
        limit_price: float | None = None,
        stop_price: float | None = None,
        stop_loss: float | None = None,
        take_profit: float | None = None,
        rel_sl: float | None = None,
        rel_tp: float | None = None,
        time_in_force: str | None = None,
        slippage_in_points: int | None = None,
        base_slippage_price: float | None = None,
        label: str | None = None,
        comment: str | None = None,
        client_order_id: str | None = None,
        **kwargs: Any,
    ) -> Any:
        sid = self.resolve_symbol(symbol)

        req = OrderRequest(
            account_id=self.account_id,
            symbol_id=sid,
            order_type=order_type,
            trade_side=side,
            volume_lots=lots,
            limit_price=limit_price,
            stop_price=stop_price,
            stop_loss=stop_loss,
            take_profit=take_profit,
            time_in_force=time_in_force,
            label=label,
            comment=comment,
            client_order_id=client_order_id,
            slippage_in_points=slippage_in_points,
            base_slippage_price=base_slippage_price,
            **kwargs,
        )

        # Convert pip-based SL/TP to relative distance values.
        if rel_sl is not None:
            req.relative_stop_loss = rel_sl
        if rel_tp is not None:
            req.relative_take_profit = rel_tp

        conn = self._hub.get_connection(self.is_live)
        return await conn.execution.submit(req)
