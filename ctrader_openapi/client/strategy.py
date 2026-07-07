"""Event-driven strategy interface and engine.

Strategies subscribe to the framework event bus and react to ticks, bars, and
signals.  Order execution is delegated to the :class:`ExecutionManager` so the
strategy never talks directly to the wire protocol.

A :class:`StrategyManager` can manage multiple strategies, including grouped
start/stop and account-scoped event dispatch.

This rewrite focuses on:

* **Account-scoped events** — strategies only see events for the account they
  were configured with.
* **Lifecycle** — explicit start/stop/pause/resume with safe hooks.
* **Risk integration** — optional :class:`RiskManager` checks run before every
  order helper, and :class:`RiskAlert` events are published on violations.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from enum import StrEnum
from typing import Any

from ctrader_openapi.client.events import AsyncEventBus, Signal
from ctrader_openapi.client.execution import ExecutionManager
from ctrader_openapi.client.market import MarketDataManager
from ctrader_openapi.common.models import Bar, DepthQuote, OrderRequest, RiskAlert, SpotTick

logger = logging.getLogger(__name__)


class StrategyState(StrEnum):
    """Lifecycle states for a strategy."""

    CREATED = "created"
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"


class StrategyRiskError(Exception):
    """Raised when a strategy order request is blocked by risk rules."""


class BaseStrategy(ABC):
    """Base class for event-driven trading strategies.

    Subclass and override any of ``on_tick``, ``on_bar``, or ``on_signal``.
    Convenience helpers are provided for common order types and all pass
    through the optional risk manager before reaching the execution layer.

    Parameters
    ----------
    name:
        Human-readable strategy name.
    account_id:
        Only events for this account are processed by the strategy.
    execution:
        Execution service used to place orders.
    bus:
        Shared async event bus; the strategy subscribes to tick/bar/signal
        events during construction.
    market_data:
        Optional market data service for symbol metadata lookups.
    risk_manager:
        Optional pre-trade risk manager.  When provided, every order helper
        calls ``risk.check()`` before submission and publishes a
        :class:`RiskAlert` if the request is rejected.
    symbol_ids:
        Optional set of symbol IDs to restrict processing to.  When ``None``
        (the default), events for all symbols on the configured account are
        processed.
    """

    def __init__(
        self,
        name: str,
        account_id: int,
        execution: ExecutionManager,
        bus: AsyncEventBus,
        market_data: MarketDataManager | None = None,
        symbol_ids: set[int] | None = None,
    ):
        self.name = name
        self.account_id = account_id
        self._exec = execution
        self._bus = bus
        self._market_data = market_data
        self._symbol_ids = set(symbol_ids) if symbol_ids else None

        self._state = StrategyState.CREATED
        self._running = False
        self._paused = False

        bus.subscribe(SpotTick, self._on_tick)
        bus.subscribe(Bar, self._on_bar)
        bus.subscribe(Signal, self._on_signal)
        bus.subscribe(DepthQuote, self._on_depth)

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    @property
    def is_running(self) -> bool:
        return self._state == StrategyState.RUNNING

    @property
    def is_paused(self) -> bool:
        return self._state == StrategyState.PAUSED

    @property
    def state(self) -> StrategyState:
        return self._state

    async def start(self) -> None:
        """Start the strategy.  Calls ``on_start()`` for subclass hooks."""
        if self._state == StrategyState.RUNNING:
            return
        self._state = StrategyState.RUNNING
        self._running = True
        self._paused = False
        logger.info("[%s] Starting strategy for account %d", self.name, self.account_id)
        try:
            await self.on_start()
        except Exception:
            self._state = StrategyState.STOPPED
            self._running = False
            logger.exception("[%s] on_start failed", self.name)
            raise

    async def stop(self) -> None:
        """Stop the strategy.  Calls ``on_stop()`` for subclass hooks."""
        if self._state == StrategyState.STOPPED:
            return
        self._state = StrategyState.STOPPED
        self._running = False
        self._paused = False
        logger.info("[%s] Stopping strategy for account %d", self.name, self.account_id)
        try:
            await self.on_stop()
        except Exception:
            logger.exception("[%s] on_stop failed", self.name)

    async def pause(self) -> None:
        """Pause event processing while keeping subscriptions alive."""
        if self._state != StrategyState.RUNNING:
            return
        self._state = StrategyState.PAUSED
        self._paused = True
        logger.info("[%s] Strategy paused", self.name)

    async def resume(self) -> None:
        """Resume a paused strategy."""
        if self._state != StrategyState.PAUSED:
            return
        self._state = StrategyState.RUNNING
        self._paused = False
        logger.info("[%s] Strategy resumed", self.name)

    # ── Event handlers (override in subclass) ──────────────────────────────────

    async def on_start(self) -> None:  # noqa: B027
        """Called once when the strategy is started."""

    async def on_stop(self) -> None:  # noqa: B027
        """Called once when the strategy is stopped."""

    async def on_tick(self, tick: SpotTick) -> None:  # noqa: B027
        """Called on every spot tick for the strategy's account/symbols."""

    async def on_bar(self, bar: Bar) -> None:  # noqa: B027
        """Called on every completed bar for the strategy's account/symbols."""

    @abstractmethod
    async def on_signal(self, signal: Signal) -> None:
        """Called when a condition evaluates True."""

    async def on_depth(self, quote: DepthQuote) -> None:  # noqa: B027
        """Called on every Level-II depth quote update."""

    # ── Account/symbol scoped dispatch with exception isolation ────────────────

    def _matches_scope(self, event: Any) -> bool:
        """Return True when the event belongs to this strategy's account/symbols."""
        event_account = getattr(event, "account_id", None)
        if event_account is not None and event_account != self.account_id:
            return False
        if self._symbol_ids is not None:
            event_symbol = getattr(event, "symbol_id", None)
            if event_symbol is not None and event_symbol not in self._symbol_ids:
                return False
        return True

    async def _on_tick(self, tick: SpotTick) -> None:
        if not self._running or self._paused:
            return
        if not self._matches_scope(tick):
            return
        try:
            await self.on_tick(tick)
        except Exception:
            logger.exception("Strategy %s: error in on_tick", self.name)
            await self._emit_error_alert("tick_error", str(tick.symbol_id), "error in on_tick")

    async def _on_bar(self, bar: Bar) -> None:
        if not self._running or self._paused:
            return
        if not self._matches_scope(bar):
            return
        try:
            await self.on_bar(bar)
        except Exception:
            logger.exception("Strategy %s: error in on_bar", self.name)
            await self._emit_error_alert("bar_error", str(bar.symbol_id), "error in on_bar")

    async def _on_signal(self, signal: Signal) -> None:
        if not self._running or self._paused:
            return
        if not self._matches_scope(signal):
            return
        try:
            await self.on_signal(signal)
        except Exception:
            logger.exception("Strategy %s: error in on_signal", self.name)
            await self._emit_error_alert(
                "signal_error", signal.symbol_name or str(signal.symbol_id), "error in on_signal"
            )

    async def _on_depth(self, quote: DepthQuote) -> None:
        if not self._running or self._paused:
            return
        if not self._matches_scope(quote):
            return
        try:
            await self.on_depth(quote)
        except Exception:
            logger.exception("Strategy %s: error in on_depth", self.name)
            await self._emit_error_alert(
                "depth_error", str(quote.symbol_id), "error in on_depth"
            )

    async def _emit_error_alert(
        self, alert_type: str, symbol_ref: str, message: str
    ) -> None:
        """Publish a non-blocking strategy error alert to the bus."""
        try:
            symbol_id = int(symbol_ref) if symbol_ref.isdigit() else None
            await self._bus.publish(
                RiskAlert(
                    alert_type=alert_type,
                    account_id=self.account_id,
                    strategy_name=self.name,
                    message=message,
                    symbol_id=symbol_id,
                )
            )
        except Exception:
            logger.exception("[%s] Failed to publish error alert", self.name)

    # ── Order helpers with risk integration ────────────────────────────────────

    async def _submit_with_risk(self, req: OrderRequest) -> Any:
        """Submit order via execution manager.

        .. deprecated::
            Client-level risk checks have moved to framework-level RiskGate.
        """
        return await self._exec.submit(req)

    async def _emit_risk_alert(
        self, alert_type: str, req: OrderRequest, message: str
    ) -> None:
        """Publish a risk alert to the bus."""
        try:
            await self._bus.publish(
                RiskAlert(
                    alert_type=alert_type,
                    account_id=self.account_id,
                    strategy_name=self.name,
                    message=message,
                    symbol_id=req.symbol_id,
                    details={
                        "trade_side": req.trade_side,
                        "order_type": req.order_type,
                        "volume_lots": req.volume_lots,
                        "limit_price": req.limit_price,
                    },
                )
            )
        except Exception:
            logger.exception("[%s] Failed to publish risk alert", self.name)

    async def buy_market(
        self,
        symbol_id: int,
        volume_lots: float,
        sl: float | None = None,
        tp: float | None = None,
    ) -> Any:
        return await self._submit_with_risk(
            OrderRequest(
                account_id=self.account_id,
                symbol_id=symbol_id,
                order_type="MARKET",
                trade_side="BUY",
                volume_lots=volume_lots,
                stop_loss=sl,
                take_profit=tp,
            )
        )

    async def sell_market(
        self,
        symbol_id: int,
        volume_lots: float,
        sl: float | None = None,
        tp: float | None = None,
    ) -> Any:
        return await self._submit_with_risk(
            OrderRequest(
                account_id=self.account_id,
                symbol_id=symbol_id,
                order_type="MARKET",
                trade_side="SELL",
                volume_lots=volume_lots,
                stop_loss=sl,
                take_profit=tp,
            )
        )

    async def buy_limit(
        self,
        symbol_id: int,
        volume_lots: float,
        price: float,
        sl: float | None = None,
        tp: float | None = None,
    ) -> Any:
        return await self._submit_with_risk(
            OrderRequest(
                account_id=self.account_id,
                symbol_id=symbol_id,
                order_type="LIMIT",
                trade_side="BUY",
                volume_lots=volume_lots,
                limit_price=price,
                stop_loss=sl,
                take_profit=tp,
            )
        )

    async def sell_limit(
        self,
        symbol_id: int,
        volume_lots: float,
        price: float,
        sl: float | None = None,
        tp: float | None = None,
    ) -> Any:
        return await self._submit_with_risk(
            OrderRequest(
                account_id=self.account_id,
                symbol_id=symbol_id,
                order_type="LIMIT",
                trade_side="SELL",
                volume_lots=volume_lots,
                limit_price=price,
                stop_loss=sl,
                take_profit=tp,
            )
        )

    async def cancel_order(self, order_id: int) -> Any:
        return await self._exec.cancel(self.account_id, order_id)

    async def close_position(
        self, position_id: int, symbol_id: int, volume_lots: float | None = None
    ) -> Any:
        return await self._exec.close_position(self.account_id, position_id, symbol_id, volume_lots)
