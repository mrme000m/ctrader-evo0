"""Pre-trade risk checks and exposure tracking.

The :class:`RiskManager` intercepts order requests before execution and can
raise :class:`RiskViolation` if a configured limit is breached.  It is intended
to be used by strategies or the backend API, not inside the protocol client.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from ctrader_openapi.common.models import OpenPosition, OrderRequest

logger = logging.getLogger(__name__)


class RiskViolation(Exception):
    """Raised when an order request breaches a risk rule."""


@dataclass
class RiskConfig:
    """Configurable risk thresholds."""

    max_position_lots: float = 10.0
    max_open_positions: int = 20
    max_daily_drawdown_pct: float = 0.05
    max_symbol_exposure_lots: float = 5.0
    max_order_volume_lots: float = 10.0
    circuit_breaker_losses: int = 5
    max_total_exposure_lots: float = 50.0


@dataclass
class RiskManager:
    """Pre-trade risk manager with circuit-breaker logic.

    Usage::

        risk = RiskManager(RiskConfig(max_position_lots=5.0))
        risk.check(order_request)
        await execution.submit(order_request)
    """

    config: RiskConfig = field(default_factory=RiskConfig)

    def __post_init__(self) -> None:
        import warnings

        warnings.warn(
            "RiskManager is deprecated: use framework.risk.RiskGate instead",
            DeprecationWarning,
            stacklevel=2,
        )
        self._open_lots: dict[int, float] = {}
        self._position_count: int = 0
        self._consecutive_losses: int = 0
        self._halted: bool = False
        self._daily_pnl: float = 0.0
        self._initial_equity: float | None = None

    # ── State updates ──────────────────────────────────────────────────────────

    def set_initial_equity(self, equity: float) -> None:
        self._initial_equity = equity

    def sync_positions(self, positions: list[OpenPosition]) -> None:
        """Rebuild exposure map from a reconcile snapshot."""
        self._open_lots.clear()
        self._position_count = len(positions)
        for pos in positions:
            delta = pos.volume_lots if pos.side == "BUY" else -pos.volume_lots
            self._open_lots[pos.symbol_id] = (
                self._open_lots.get(pos.symbol_id, 0.0) + delta
            )

    def record_fill(
        self, symbol_id: int, lots: float, side: str, pnl: float = 0.0
    ) -> None:
        """Update exposure after a fill (negative PnL counts as a loss)."""
        delta = lots if side == "BUY" else -lots
        self._open_lots[symbol_id] = self._open_lots.get(symbol_id, 0.0) + delta
        self._position_count += 1
        self._update_pnl(pnl)

    def record_close(
        self, symbol_id: int, lots: float, pnl: float = 0.0
    ) -> None:
        """Update exposure after a position close."""
        current = self._open_lots.get(symbol_id, 0.0)
        # Reduce exposure toward zero by `lots` amount.
        if current >= 0:
            remaining = max(0.0, current - lots)
        else:
            remaining = min(0.0, current + lots)
        if abs(remaining) < 1e-9:
            self._open_lots.pop(symbol_id, None)
        else:
            self._open_lots[symbol_id] = remaining
        self._position_count = max(0, self._position_count - 1)
        self._update_pnl(pnl)

    def _update_pnl(self, pnl: float) -> None:
        self._daily_pnl += pnl
        if pnl < 0:
            self._consecutive_losses += 1
            if self._consecutive_losses >= self.config.circuit_breaker_losses:
                self._halt("too many consecutive losses")
        else:
            self._consecutive_losses = 0

        if self._check_drawdown():
            self._halt("max drawdown exceeded")

    def _halt(self, reason: str) -> None:
        if not self._halted:
            self._halted = True
            logger.warning("Circuit breaker triggered: %s", reason)

    # ── Checks ─────────────────────────────────────────────────────────────────

    def check(self, req: OrderRequest) -> None:
        """Run all risk checks.  Raises RiskViolation on breach."""
        if self._halted:
            raise RiskViolation("Circuit breaker active — trading halted")

        if req.volume_lots > self.config.max_order_volume_lots:
            raise RiskViolation(
                f"Order volume {req.volume_lots} lots exceeds max allowed "
                f"{self.config.max_order_volume_lots}"
            )
        if req.volume_lots > self.config.max_position_lots:
            raise RiskViolation(
                f"Order size {req.volume_lots} lots exceeds max position size "
                f"{self.config.max_position_lots}"
            )

        current_symbol = self._open_lots.get(req.symbol_id, 0.0)
        if abs(current_symbol) + req.volume_lots > self.config.max_symbol_exposure_lots:
            raise RiskViolation(
                f"Symbol exposure limit {self.config.max_symbol_exposure_lots} lots "
                f"would be exceeded (current {current_symbol:.2f}, requested {req.volume_lots:.2f})"
            )

        total = sum(abs(v) for v in self._open_lots.values()) + req.volume_lots
        if total > self.config.max_total_exposure_lots:
            raise RiskViolation(
                f"Total exposure limit {self.config.max_total_exposure_lots} lots would be exceeded"
            )

        if self._position_count >= self.config.max_open_positions:
            raise RiskViolation(
                f"Max open positions reached ({self.config.max_open_positions})"
            )

    def _check_drawdown(self) -> bool:
        if self._initial_equity is None or self._daily_pnl >= 0:
            return False
        drawdown = abs(self._daily_pnl) / self._initial_equity
        return drawdown >= self.config.max_daily_drawdown_pct

    # ── Public accessors ───────────────────────────────────────────────────────

    def reset_circuit_breaker(self) -> None:
        """Manually reset the circuit breaker and daily PnL tracker."""
        self._halted = False
        self._consecutive_losses = 0
        self._daily_pnl = 0.0

    def get_exposure(self, symbol_id: int) -> float:
        return self._open_lots.get(symbol_id, 0.0)

    @property
    def is_halted(self) -> bool:
        return self._halted

    @property
    def position_count(self) -> int:
        return self._position_count

    @property
    def total_exposure_lots(self) -> float:
        return sum(abs(v) for v in self._open_lots.values())
