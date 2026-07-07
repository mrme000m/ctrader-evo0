"""Per-account state management with reconciliation and event-driven updates.

The :class:`AccountStateManager` is the single source of truth for live
position, order, and exposure state across all trading accounts.  It replaces
the untyped ``dict[str, Any]`` records that were previously scattered across
:class:`MultiAccountConnection` and :class:`CTraderSession`.

State is updated in two ways:

1. **Reconciliation** — a full snapshot from ``ProtoOAGetReconcileReq`` that
   clears and rebuilds positions, orders, and exposure.
2. **Execution events** — incremental updates from ``ProtoOAExecutionEvent``
   that mutate positions, orders, and exposure atomically.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from ctrader_openapi.common.enums import ExecutionType, OrderSide, OrderType
from ctrader_openapi.common.models import (
    AccountState,
    OpenPosition,
    Order,
    SymbolInfo,
)
from ctrader_openapi.common.utils import api_volume_to_lots

logger = logging.getLogger(__name__)


class AccountStateManager:
    """Manages :class:`AccountState` for multiple trading accounts."""

    def __init__(self) -> None:
        self._states: dict[int, AccountState] = {}

    def get(self, account_id: int) -> AccountState | None:
        """Return the state for ``account_id`` or ``None``."""
        return self._states.get(account_id)

    def get_or_create(self, account_id: int, environment: str = "demo") -> AccountState:
        """Return the state, creating an empty one if needed."""
        state = self._states.get(account_id)
        if state is None:
            state = AccountState(account_id=account_id, environment=environment)
            self._states[account_id] = state
        return state

    def remove(self, account_id: int) -> AccountState | None:
        """Remove and return the state for ``account_id``."""
        return self._states.pop(account_id, None)

    @property
    def account_ids(self) -> set[int]:
        return set(self._states.keys())

    @property
    def all_states(self) -> dict[int, AccountState]:
        return dict(self._states)

    # ── Reconciliation ─────────────────────────────────────────────────────────

    def reconcile(
        self,
        account_id: int,
        proto_res: Any,
        symbol_lookup: dict[int, SymbolInfo] | None = None,
    ) -> AccountState:
        """Rebuild state from a ``ProtoOAGetReconcileRes`` response.

        Parameters
        ----------
        account_id:
            The cTID trader account ID.
        proto_res:
            The raw protobuf reconcile response containing ``position`` and
            ``order`` repeated fields.
        symbol_lookup:
            Optional mapping of symbol_id → SymbolInfo for name/lot_size
            resolution.  If absent, symbol names fall back to string IDs.
        """
        state = self.get_or_create(account_id)
        state.positions.clear()
        state.orders.clear()
        state.exposure.clear()

        lookup = symbol_lookup or {}

        for pos in getattr(proto_res, "position", []):
            position = self._parse_position(pos, account_id, lookup)
            if position is not None:
                state.positions[position.position_id] = position
                delta = position.volume_lots if position.side == "BUY" else -position.volume_lots
                state.exposure[position.symbol_id] = (
                    state.exposure.get(position.symbol_id, 0.0) + delta
                )

        for ord_msg in getattr(proto_res, "order", []):
            order = self._parse_order(ord_msg, account_id, lookup)
            if order is not None:
                state.orders[order.order_id] = order

        state.last_reconciled = time.time()
        state.authorized = True
        logger.info(
            "Account %d reconciled: %d positions, %d orders",
            account_id,
            len(state.positions),
            len(state.orders),
        )
        return state

    # ── Execution event updates ────────────────────────────────────────────────

    def on_execution(
        self,
        account_id: int,
        event_type: str,
        order_id: int | None = None,
        position_id: int | None = None,
        symbol_id: int | None = None,
        side: str | None = None,
        volume_lots: float = 0.0,
        price: float | None = None,
    ) -> None:
        """Apply an execution event to the account state.

        This is called after the event has been normalised into domain values.
        """
        state = self._states.get(account_id)
        if state is None:
            return

        state.event_count += 1
        state.last_event_time = time.time()

        if event_type in (
            ExecutionType.ORDER_FILLED.value,
            ExecutionType.ORDER_PARTIAL_FILL.value,
        ):
            self._apply_fill(state, order_id, position_id, symbol_id, side, volume_lots, price)
        elif event_type == ExecutionType.ORDER_CANCELLED.value:
            if order_id is not None:
                state.orders.pop(order_id, None)
        elif event_type == ExecutionType.ORDER_ACCEPTED.value:
            if order_id is not None and symbol_id is not None:
                state.orders[order_id] = Order(
                    order_id=order_id,
                    account_id=account_id,
                    symbol_id=symbol_id,
                    symbol_name=str(symbol_id),
                    side=side or "BUY",
                    order_type="UNKNOWN",
                    volume_lots=volume_lots,
                )

    def _apply_fill(
        self,
        state: AccountState,
        order_id: int | None,
        position_id: int | None,
        symbol_id: int | None,
        side: str | None,
        volume_lots: float,
        price: float | None,
    ) -> None:
        if position_id is not None and symbol_id is not None and side is not None:
            delta = volume_lots if side == "BUY" else -volume_lots
            state.exposure[symbol_id] = state.exposure.get(symbol_id, 0.0) + delta
            if abs(state.exposure[symbol_id]) < 1e-9:
                state.exposure.pop(symbol_id, None)
                state.positions.pop(position_id, None)
            else:
                pos = state.positions.get(position_id)
                if pos is None:
                    state.positions[position_id] = OpenPosition(
                        position_id=position_id,
                        account_id=state.account_id,
                        symbol_id=symbol_id,
                        symbol_name=str(symbol_id),
                        side=side,
                        volume_lots=volume_lots,
                        open_price=price or 0.0,
                    )
                else:
                    pos.volume_lots = abs(state.exposure[symbol_id])
        if order_id is not None:
            state.orders.pop(order_id, None)

    # ── Financials ─────────────────────────────────────────────────────────────

    def update_financials(
        self,
        account_id: int,
        balance: float | None = None,
        equity: float | None = None,
        margin: float | None = None,
        free_margin: float | None = None,
    ) -> None:
        """Update account financial metrics from a trader profile update."""
        state = self._states.get(account_id)
        if state is None:
            return
        if balance is not None:
            state.balance = balance
        if equity is not None:
            state.equity = equity
        if margin is not None:
            state.margin = margin
        if free_margin is not None:
            state.free_margin = free_margin

    # ── Symbol management ──────────────────────────────────────────────────────

    def update_symbol(self, account_id: int, info: SymbolInfo) -> None:
        state = self._states.get(account_id)
        if state is not None:
            state.symbols[info.symbol_id] = info

    def get_symbol(self, account_id: int, symbol_id: int) -> SymbolInfo | None:
        state = self._states.get(account_id)
        if state is None:
            return None
        return state.symbols.get(symbol_id)

    # ── Parsing helpers ────────────────────────────────────────────────────────

    @staticmethod
    def _parse_position(
        pos: Any,
        account_id: int,
        lookup: dict[int, SymbolInfo],
    ) -> OpenPosition | None:
        pos_id = getattr(pos, "positionId", None)
        if pos_id is None:
            return None
        td = getattr(pos, "tradeData", None)
        if td is None:
            return None
        symbol_id = getattr(td, "symbolId", 0)
        info = lookup.get(symbol_id)
        lot_size = info.lot_size if info else 100_000
        symbol_name = info.name if info else str(symbol_id)
        raw_vol = getattr(td, "volume", 0)
        side_code = getattr(td, "tradeSide", 0)
        try:
            side = OrderSide.from_value(side_code).value
        except Exception:
            side = "BUY"
        return OpenPosition(
            position_id=pos_id,
            account_id=account_id,
            symbol_id=symbol_id,
            symbol_name=symbol_name,
            side=side,
            volume_lots=api_volume_to_lots(raw_vol, lot_size),
            open_price=getattr(pos, "price", 0.0),
            stop_loss=getattr(pos, "stopLoss", None) or None,
            take_profit=getattr(pos, "takeProfit", None) or None,
            swap=getattr(pos, "swap", 0.0),
            commission=getattr(pos, "commission", 0.0),
            used_margin=getattr(pos, "usedMargin", 0.0),
        )

    @staticmethod
    def _parse_order(
        ord_msg: Any,
        account_id: int,
        lookup: dict[int, SymbolInfo],
    ) -> Order | None:
        order_id = getattr(ord_msg, "orderId", None)
        if order_id is None:
            return None
        symbol_id = getattr(ord_msg, "symbolId", 0)
        info = lookup.get(symbol_id)
        lot_size = info.lot_size if info else 100_000
        symbol_name = info.name if info else str(symbol_id)
        raw_vol = getattr(ord_msg, "volume", 0)
        side_code = getattr(ord_msg, "tradeSide", 0)
        try:
            side = OrderSide.from_value(side_code).value
        except Exception:
            side = "BUY"
        order_type_code = getattr(ord_msg, "orderType", 0)
        try:
            order_type = OrderType.from_value(order_type_code).value
        except Exception:
            order_type = "MARKET"
        return Order(
            order_id=order_id,
            account_id=account_id,
            symbol_id=symbol_id,
            symbol_name=symbol_name,
            side=side,
            order_type=order_type,
            volume_lots=api_volume_to_lots(raw_vol, lot_size),
            limit_price=getattr(ord_msg, "limitPrice", None) or None,
            stop_price=getattr(ord_msg, "stopPrice", None) or None,
            stop_loss=getattr(ord_msg, "stopLoss", None) or None,
            take_profit=getattr(ord_msg, "takeProfit", None) or None,
        )
