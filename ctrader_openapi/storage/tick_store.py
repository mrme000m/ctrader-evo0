"""Abstract tick/bar persistence interface."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from typing import Any

from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick


class TickStore(ABC):
    """Pluggable persistence for ticks and bars.

    Implementations must be safe to call from async event loops.  All methods
    are async even if the underlying storage engine is synchronous — callers
    should assume IO is performed.
    """

    @abstractmethod
    async def store_tick(self, tick: SpotTick) -> None:
        """Persist a single spot tick."""
        ...

    @abstractmethod
    async def store_bar(self, bar: Bar) -> None:
        """Persist a single OHLCV bar."""
        ...

    @abstractmethod
    async def store_ticks(self, ticks: Sequence[SpotTick]) -> None:
        """Persist many ticks in a single batch."""
        ...

    @abstractmethod
    async def store_bars(self, bars: Sequence[Bar]) -> None:
        """Persist many bars in a single batch."""
        ...

    @abstractmethod
    async def store_depth_quote(self, quote: DepthQuote) -> None:
        """Persist a single Level-II depth quote."""
        ...

    @abstractmethod
    async def store_depth_quotes(self, quotes: Sequence[DepthQuote]) -> None:
        """Persist many depth quotes in a single batch."""
        ...

    @abstractmethod
    async def get_depth_quotes(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[DepthQuote]:
        """Return depth quotes for a symbol in the inclusive time range."""
        ...

    @abstractmethod
    async def get_ticks(
        self,
        symbol_id: int,
        from_timestamp_ms: int,
        to_timestamp_ms: int,
        limit: int = 10000,
        offset: int = 0,
        account_id: int | None = None,
    ) -> list[SpotTick]:
        """Return ticks for a symbol in the inclusive time range."""
        ...

    @abstractmethod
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
        """Return bars for a symbol and period in the inclusive time range."""
        ...

    @abstractmethod
    async def close(self) -> None:
        """Release any resources held by the store."""
        ...

    async def delete_older_than(
        self, timestamp_ms: int, table: str | None = None, max_delete: int = 0
    ) -> int:
        """Optional retention helper.  Default implementation does nothing.

        Parameters
        ----------
        timestamp_ms:
            Delete rows with ``timestamp_ms <`` this value.
        table:
            If given, restrict deletion to this table (``ticks``, ``bars``,
            ``depth_events`` / ``depth_quotes`` depending on implementation).
            When ``None`` the default behaviour is implementation-defined.
        max_delete:
            Soft limit on rows to delete in one call (``0`` = unlimited).
        """
        return 0

    def to_dict(self) -> dict[str, Any]:
        """Return a short description for dashboards."""
        return {"type": self.__class__.__name__}
