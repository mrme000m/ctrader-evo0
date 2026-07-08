"""RetentionManager — automated background pruning."""

from __future__ import annotations

import asyncio
import contextlib
import time

from ctrader_openapi.market_data.store import MarketDataStore


class RetentionManager:
    """Periodic background pruning based on per-table age policies."""

    def __init__(self, store: MarketDataStore, policy: dict[str, int]) -> None:
        self.store = store
        self.policy = policy  # table_name -> max_age_ms
        self._task: asyncio.Task | None = None
        self._interval_seconds = 3600

    async def start(self, interval_seconds: int = 3600) -> None:
        self._interval_seconds = interval_seconds
        self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def run_once(self) -> dict[str, int]:
        now = int(time.time() * 1000)
        results: dict[str, int] = {}
        for table, max_age_ms in self.policy.items():
            cutoff = now - max_age_ms
            deleted = await self.store.prune(table, older_than_ms=cutoff)
            results[table] = deleted
        return results

    async def _run_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._interval_seconds)
                await self.run_once()
            except asyncio.CancelledError:
                break
