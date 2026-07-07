"""Multi-strategy lifecycle manager.

Provides a central registry for :class:`BaseStrategy` instances and supports
bulk lifecycle operations (start/stop/pause/resume) as well as account-scoped
introspection.
"""

from __future__ import annotations

import logging
from typing import Any

from ctrader_openapi.client.strategy import BaseStrategy

logger = logging.getLogger(__name__)


class StrategyManager:
    """Manages the lifecycle of multiple strategies on a shared event bus.

    Each strategy keeps its own event-bus subscription, so registration is
    lightweight and focused on bookkeeping.

    Example
    -------
    .. code-block:: python

        manager = StrategyManager()
        manager.register(RsiStrategy(...))
        manager.register(EmaStrategy(...))
        await manager.start_all()
        await manager.stop_all()
    """

    def __init__(self) -> None:
        self._strategies: dict[str, BaseStrategy] = {}
        self._by_account: dict[int, set[str]] = {}

    @property
    def strategy_names(self) -> list[str]:
        return list(self._strategies.keys())

    @property
    def account_ids(self) -> set[int]:
        return set(self._by_account.keys())

    def register(self, strategy: BaseStrategy) -> None:
        """Register a strategy for lifecycle management."""
        if strategy.name in self._strategies:
            raise ValueError(f"Strategy already registered: {strategy.name}")
        self._strategies[strategy.name] = strategy
        self._by_account.setdefault(strategy.account_id, set()).add(strategy.name)
        logger.info("Registered strategy %s for account %d", strategy.name, strategy.account_id)

    def unregister(self, name: str) -> BaseStrategy | None:
        """Remove a strategy from management without stopping it."""
        strategy = self._strategies.pop(name, None)
        if strategy is None:
            return None
        self._by_account.get(strategy.account_id, set()).discard(name)
        if strategy.account_id in self._by_account and not self._by_account[strategy.account_id]:
            del self._by_account[strategy.account_id]
        return strategy

    async def start_all(self) -> None:
        """Start every registered strategy."""
        for strategy in self._strategies.values():
            await strategy.start()

    async def stop_all(self) -> None:
        """Stop every registered strategy."""
        for strategy in list(self._strategies.values()):
            await strategy.stop()

    async def pause_all(self) -> None:
        """Pause every running strategy."""
        for strategy in self._strategies.values():
            await strategy.pause()

    async def resume_all(self) -> None:
        """Resume every paused strategy."""
        for strategy in self._strategies.values():
            await strategy.resume()

    def get(self, name: str) -> BaseStrategy | None:
        """Return a registered strategy by name."""
        return self._strategies.get(name)

    def for_account(self, account_id: int) -> list[BaseStrategy]:
        """Return all strategies listening to ``account_id``."""
        return [
            self._strategies[name]
            for name in self._by_account.get(account_id, set())
            if name in self._strategies
        ]

    def summary(self) -> dict[str, Any]:
        """Return JSON-serialisable status for dashboards."""
        by_state: dict[str, int] = {"running": 0, "paused": 0, "stopped": 0, "created": 0}
        by_account: dict[str, int] = {}
        for strategy in self._strategies.values():
            by_state[strategy.state.value] = by_state.get(strategy.state.value, 0) + 1
            by_account[str(strategy.account_id)] = by_account.get(str(strategy.account_id), 0) + 1
        return {
            "total_strategies": len(self._strategies),
            "by_state": by_state,
            "by_account": by_account,
        }
