"""No-op tick store used as the default when persistence is disabled."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick
from ctrader_openapi.storage.tick_store import TickStore


class NoOpTickStore(TickStore):
    """Tick store that discards all writes and returns empty reads.

    This is the safe default: it costs no IO and never blocks the event loop.
    """

    async def store_tick(self, tick: SpotTick) -> None:
        pass

    async def store_bar(self, bar: Bar) -> None:
        pass

    async def store_ticks(self, ticks: Sequence[SpotTick]) -> None:
        pass

    async def store_bars(self, bars: Sequence[Bar]) -> None:
        pass

    async def store_depth_quote(self, quote: DepthQuote) -> None:
        pass

    async def store_depth_quotes(self, quotes: Sequence[DepthQuote]) -> None:
        pass

    async def get_depth_quotes(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[DepthQuote]:
        return []

    async def get_ticks(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[SpotTick]:
        return []

    async def get_bars(
        self,
        symbol_id: int,
        period: str,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[Bar]:
        return []

    async def close(self) -> None:
        pass

    def to_dict(self) -> dict[str, Any]:
        return {"type": "NoOpTickStore"}
