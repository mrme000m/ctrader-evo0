"""Market data subscriptions, normalisation, and caching.

This module bridges the raw protobuf event stream and the framework's domain
models (:class:`SpotTick`, :class:`Bar`, :class:`DepthQuote`).  It keeps a
cache of symbol metadata so prices and volumes can be decoded automatically.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ctrader_openapi.client.messages import (
    ProtoOADepthEvent,
    ProtoOAGetTickDataReq,
    ProtoOAGetTickDataRes,
    ProtoOAGetTrendbarsReq,
    ProtoOAGetTrendbarsRes,
    ProtoOASpotEvent,
    ProtoOASubscribeDepthQuotesReq,
    ProtoOASubscribeLiveTrendbarReq,
    ProtoOASubscribeSpotsReq,
    ProtoOASymbolByIdReq,
    ProtoOASymbolCategoryListReq,
    ProtoOASymbolChangedEvent,
    ProtoOASymbolsForConversionReq,
    ProtoOASymbolsListReq,
    ProtoOAAssetListReq,
    ProtoOAAssetClassListReq,
    ProtoOAUnsubscribeLiveTrendbarReq,
    ProtoOAUnsubscribeSpotsReq,
)
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.common.enums import TrendbarPeriod
from ctrader_openapi.common.models import (
    AssetClass,
    AssetInfo,
    Bar,
    ConversionSymbol,
    DepthQuote,
    SpotTick,
    SymbolCategory,
    SymbolInfo,
)

from ctrader_openapi.common.utils import price_from_relative, volume_from_api
from ctrader_openapi.storage.noop_store import NoOpTickStore
from ctrader_openapi.storage.tick_store import TickStore

logger = logging.getLogger(__name__)


class MarketDataManager:
    """Manages subscriptions and normalises protobuf market-data events.

    Parameters
    ----------
    protocol:
        The protocol client used to send subscription requests.
    """

    def __init__(
        self,
        protocol: CTraderProtocolClient,
        auto_subscribe: bool = True,
        tick_store: TickStore | None = None,
    ):
        self._proto = protocol
        self._symbols: dict[int, SymbolInfo] = {}
        self._subscribed_spots: dict[int, set[int]] = {}
        self._subscribed_bars: dict[int, set[str]] = {}
        self._subscribed_depth: dict[int, set[int]] = {}
        self._last_ticks: dict[int, SpotTick] = {}
        self._tick_store = tick_store or NoOpTickStore()

        # Register protobuf event handlers unless the caller (e.g. a connection
        # orchestrator) wants to wire them itself to avoid duplicate dispatch.
        if auto_subscribe:
            self._proto.subscribe(ProtoOASpotEvent().payloadType, self._on_spot_event)
            self._proto.subscribe(ProtoOADepthEvent().payloadType, self._on_depth_event)
            self._proto.subscribe(
                ProtoOASymbolChangedEvent().payloadType, self._on_symbol_changed
            )

    # ── Symbol metadata ────────────────────────────────────────────────────────

    def register_symbol(
        self,
        symbol_id: int,
        name: str,
        digits: int = 5,
        pip_size: float | None = None,
        **kwargs: Any,
    ) -> SymbolInfo:
        """Register symbol metadata for price/volume decoding."""
        if pip_size is None:
            pip_size = 10 ** (-digits)
        info = SymbolInfo(
            symbol_id=symbol_id,
            name=name,
            digits=digits,
            pip_size=pip_size,
            **kwargs,
        )
        self._symbols[symbol_id] = info
        return info

    def register_symbols(self, symbols: dict[int, dict]) -> None:
        """Bulk-register symbols."""
        for sid, data in symbols.items():
            self.register_symbol(sid, **data)

    def get_symbol(self, symbol_id: int) -> SymbolInfo | None:
        """Return cached symbol metadata or None."""
        return self._symbols.get(symbol_id)

    def resolve_symbol(self, name: str) -> int | None:
        """Resolve a symbol name to its cached id, or None if not loaded."""
        name_upper = name.upper()
        for info in self._symbols.values():
            if info.name.upper() == name_upper:
                return info.symbol_id
        return None

    async def enrich_symbols(self, symbol_ids: list[int], account_id: int) -> None:
        """Fetch full symbol details and update the cache."""
        if not symbol_ids:
            return
        req = ProtoOASymbolByIdReq()
        req.ctidTraderAccountId = account_id
        req.symbolId.extend(symbol_ids)
        res = await self._proto.send_wait(req)

        for sym in getattr(res, "symbol", []):
            sid = sym.symbolId
            digits = getattr(sym, "digits", 5)
            existing = self._symbols.get(sid)
            name = existing.name if existing else str(sid)

            # Protobuf volume fields are in hundredths of a unit.
            lot_size_raw = getattr(sym, "lotSize", 0) or 0
            min_volume_raw = getattr(sym, "minVolume", 0) or 0
            step_volume_raw = getattr(sym, "stepVolume", 0) or 0
            max_volume_raw = getattr(sym, "maxVolume", 0) or 0

            self._symbols[sid] = SymbolInfo(
                symbol_id=sid,
                name=name,
                digits=digits,
                pip_size=10 ** (-digits),
                min_volume=int(min_volume_raw // 100),
                step_volume=int(step_volume_raw // 100),
                lot_size=int(lot_size_raw // 100) if lot_size_raw else 100_000,
                max_volume=int(max_volume_raw // 100) if max_volume_raw else 0,
                enabled=getattr(sym, "enabled", True),
            )

    async def load_symbols(self, account_id: int, enrich_limit: int = 200) -> list[int]:
        """Load the account's symbol list and optionally enrich the first N."""
        req = ProtoOASymbolsListReq()
        req.ctidTraderAccountId = account_id
        res = await self._proto.send_wait(req)

        loaded_ids: list[int] = []
        for sym in getattr(res, "symbol", []):
            sid = getattr(sym, "symbolId", None)
            name = getattr(sym, "symbolName", None) or str(sid)
            if sid is None:
                continue
            self.register_symbol(sid, name)
            loaded_ids.append(sid)

        if loaded_ids:
            await self.enrich_symbols(loaded_ids[:enrich_limit], account_id)
            logger.info("Loaded %d symbols for account %d", len(loaded_ids), account_id)
        return loaded_ids

    # ── Price helpers ──────────────────────────────────────────────────────────

    def _digits(self, symbol_id: int) -> int:
        info = self._symbols.get(symbol_id)
        return info.digits if info else 5

    def _name(self, symbol_id: int) -> str:
        info = self._symbols.get(symbol_id)
        return info.name if info else str(symbol_id)

    def _lot_size(self, symbol_id: int) -> int:
        info = self._symbols.get(symbol_id)
        return info.lot_size if info and info.lot_size else 100_000

    # ── Subscriptions ──────────────────────────────────────────────────────────

    @property
    def live_ticks(self) -> dict[int, SpotTick]:
        """Live tick cache, keyed by symbol_id.  Shared reference for consumers."""
        return self._last_ticks

    def get_last_tick(self, symbol_id: int) -> SpotTick | None:
        return self._last_ticks.get(symbol_id)

    def get_last_price(self, symbol_id: int, side: str = "ask") -> float | None:
        tick = self._last_ticks.get(symbol_id)
        if tick is None:
            return None
        return tick.ask if side.lower() == "ask" else tick.bid

    async def subscribe_spots(
        self, account_id: int, symbol_ids: list[int], force: bool = False
    ) -> None:
        current = self._subscribed_spots.setdefault(account_id, set())
        if force:
            new_ids = list(symbol_ids)
        else:
            new_ids = [s for s in symbol_ids if s not in current]
        if not new_ids:
            return
        req = ProtoOASubscribeSpotsReq()
        req.ctidTraderAccountId = account_id
        req.symbolId.extend(new_ids)
        req.subscribeToSpotTimestamp = True
        await self._proto.send_wait(req)
        current.update(new_ids)
        logger.info("Subscribed to spots for account %d: %s", account_id, new_ids)

    async def subscribe_live_bars(
        self, account_id: int, symbol_id: int, period: str
    ) -> None:
        await self.subscribe_spots(account_id, [symbol_id])
        req = ProtoOASubscribeLiveTrendbarReq()
        req.ctidTraderAccountId = account_id
        req.symbolId = symbol_id
        req.period = TrendbarPeriod(period).to_proto()
        await self._proto.send_wait(req)
        self._subscribed_bars.setdefault(symbol_id, set()).add(period)
        logger.info("Subscribed to live bars %s %s", symbol_id, period)

    async def unsubscribe_live_bars(
        self, account_id: int, symbol_id: int, period: str
    ) -> None:
        req = ProtoOAUnsubscribeLiveTrendbarReq()
        req.ctidTraderAccountId = account_id
        req.symbolId = symbol_id
        req.period = TrendbarPeriod(period).to_proto()
        await self._proto.send_wait(req)
        self._subscribed_bars.get(symbol_id, set()).discard(period)
        logger.info("Unsubscribed from live bars %s %s", symbol_id, period)

    async def subscribe_depth(
        self, account_id: int, symbol_ids: list[int], force: bool = False
    ) -> None:
        current = self._subscribed_depth.setdefault(account_id, set())
        if force:
            new_ids = list(symbol_ids)
        else:
            new_ids = [s for s in symbol_ids if s not in current]
        if not new_ids:
            return
        req = ProtoOASubscribeDepthQuotesReq()
        req.ctidTraderAccountId = account_id
        req.symbolId.extend(new_ids)
        await self._proto.send_wait(req)
        current.update(new_ids)
        logger.info("Subscribed to depth: %s", new_ids)

    async def unsubscribe_depth(
        self, account_id: int, symbol_ids: list[int]
    ) -> None:
        current = self._subscribed_depth.get(account_id, set())
        ids = [s for s in symbol_ids if s in current]
        if not ids:
            return
        req = ProtoOAUnsubscribeDepthQuotesReq()
        req.ctidTraderAccountId = account_id
        req.symbolId.extend(ids)
        await self._proto.send_wait(req)
        current.difference_update(ids)
        logger.info("Unsubscribed from depth for account %d: %s", account_id, ids)

    async def unsubscribe_spots(self, account_id: int, symbol_ids: list[int]) -> None:
        current = self._subscribed_spots.get(account_id, set())
        ids = [s for s in symbol_ids if s in current]
        if not ids:
            return
        req = ProtoOAUnsubscribeSpotsReq()
        req.ctidTraderAccountId = account_id
        req.symbolId.extend(ids)
        await self._proto.send_wait(req)
        current.difference_update(ids)

    # ── Historical data ────────────────────────────────────────────────────────

    async def get_historical_bars(
        self,
        account_id: int,
        symbol_id: int,
        period: str,
        from_timestamp: int = 0,
        to_timestamp: int = 0,
        count: int = 0,
    ) -> list[Bar]:
        """Fetch historical OHLCV bars and return parsed :class:`Bar` objects."""
        req = ProtoOAGetTrendbarsReq()
        req.ctidTraderAccountId = account_id
        req.symbolId = symbol_id
        req.period = TrendbarPeriod(period).to_proto()
        req.fromTimestamp = from_timestamp
        req.toTimestamp = to_timestamp
        if count:
            req.count = count
        res: ProtoOAGetTrendbarsRes = await self._proto.send_wait(req)
        return self._parse_trendbars_res(res, symbol_id, account_id)

    async def get_historical_ticks(
        self,
        account_id: int,
        symbol_id: int,
        from_timestamp: int,
        to_timestamp: int,
        quote_type: int = 1,
    ) -> list[SpotTick]:
        """Fetch historical tick data and return parsed :class:`SpotTick` objects."""
        req = ProtoOAGetTickDataReq()
        req.ctidTraderAccountId = account_id
        req.symbolId = symbol_id
        req.type = quote_type
        req.fromTimestamp = from_timestamp
        req.toTimestamp = to_timestamp
        res: ProtoOAGetTickDataRes = await self._proto.send_wait(req)
        return self._parse_tick_data_res(res, symbol_id, account_id)

    def _parse_trendbars_res(
        self, res: ProtoOAGetTrendbarsRes, symbol_id: int, account_id: int
    ) -> list[Bar]:
        """Convert a ``ProtoOAGetTrendbarsRes`` into domain :class:`Bar` objects."""
        bars: list[Bar] = []
        name = self._name(symbol_id)
        digits = self._digits(symbol_id)
        for tb in getattr(res, "trendbar", []):
            low = price_from_relative(tb.low, digits)
            bars.append(
                Bar(
                    symbol_id=symbol_id,
                    symbol_name=name,
                    period=TrendbarPeriod.from_value(tb.period).value,
                    open=price_from_relative(tb.low + tb.deltaOpen, digits),
                    high=price_from_relative(tb.low + tb.deltaHigh, digits),
                    low=low,
                    close=price_from_relative(tb.low + tb.deltaClose, digits),
                    volume=volume_from_api(tb.volume),
                    timestamp_ms=getattr(tb, "utcTimestampInMinutes", 0) * 60_000,
                    account_id=account_id,
                )
            )
        return bars

    def _parse_tick_data_res(
        self, res: ProtoOAGetTickDataRes, symbol_id: int, account_id: int
    ) -> list[SpotTick]:
        """Convert a ``ProtoOAGetTickDataRes`` into domain :class:`SpotTick` objects.

        ``ProtoOATickData`` stores tick prices in a single ``tick`` integer field
        (matching the spot-event encoding) plus a ``timestamp``.
        """
        ticks: list[SpotTick] = []
        name = self._name(symbol_id)
        digits = self._digits(symbol_id)
        for td in getattr(res, "tickData", []):
            price = price_from_relative(getattr(td, "tick", 0), digits)
            ticks.append(
                SpotTick(
                    symbol_id=symbol_id,
                    symbol_name=name,
                    bid=price,
                    ask=price,
                    timestamp_ms=getattr(td, "timestamp", 0),
                    account_id=account_id,
                )
            )
        return ticks

    # ── Symbol exploration ────────────────────────────────────────────────────

    async def get_asset_list(self, account_id: int) -> list[AssetInfo]:
        """Fetch the list of assets available for the account."""
        req = ProtoOAAssetListReq()
        req.ctidTraderAccountId = account_id
        res = await self._proto.send_wait(req)
        return [
            AssetInfo(
                asset_id=getattr(a, "assetId", 0),
                name=getattr(a, "name", ""),
                display_name=getattr(a, "displayName", ""),
            )
            for a in getattr(res, "asset", [])
        ]

    async def get_asset_class_list(self, account_id: int) -> list[AssetClass]:
        """Fetch the list of asset classes available for the account."""
        req = ProtoOAAssetClassListReq()
        req.ctidTraderAccountId = account_id
        res = await self._proto.send_wait(req)
        return [
            AssetClass(
                id=getattr(c, "id", 0),
                name=getattr(c, "name", ""),
            )
            for c in getattr(res, "assetClass", [])
        ]

    async def get_symbol_category_list(self, account_id: int) -> list[SymbolCategory]:
        """Fetch the list of symbol categories available for the account."""
        req = ProtoOASymbolCategoryListReq()
        req.ctidTraderAccountId = account_id
        res = await self._proto.send_wait(req)
        return [
            SymbolCategory(
                id=getattr(c, "id", 0),
                name=getattr(c, "name", ""),
                is_default=getattr(c, "isDefault", False),
            )
            for c in getattr(res, "symbolCategory", [])
        ]

    async def get_symbols_for_conversion(
        self, account_id: int, first_asset_id: int, last_asset_id: int
    ) -> list[ConversionSymbol]:
        """Fetch symbols that can be used for currency conversion between two assets."""
        req = ProtoOASymbolsForConversionReq()
        req.ctidTraderAccountId = account_id
        req.firstAssetId = first_asset_id
        req.lastAssetId = last_asset_id
        res = await self._proto.send_wait(req)
        return [
            ConversionSymbol(
                symbol_id=getattr(s, "symbolId", 0),
                symbol_name=getattr(s, "symbolName", ""),
            )
            for s in getattr(res, "symbol", [])
        ]

    # ── Event handlers ─────────────────────────────────────────────────────────

    async def _on_spot_event(self, msg: Any) -> None:
        symbol_id = msg.symbolId
        account_id = getattr(msg, "ctidTraderAccountId", 0)
        digits = self._digits(symbol_id)
        name = self._name(symbol_id)

        if msg.HasField("bid") and msg.HasField("ask"):
            tick = SpotTick(
                symbol_id=symbol_id,
                symbol_name=name,
                bid=price_from_relative(msg.bid, digits),
                ask=price_from_relative(msg.ask, digits),
                timestamp_ms=getattr(msg, "timestamp", 0),
                account_id=account_id,
            )
            self._last_ticks[symbol_id] = tick
            await self._emit(tick, account_id=account_id)
            await self._persist(tick)

        for tb in msg.trendbar:
            low = price_from_relative(tb.low, digits)
            bar = Bar(
                symbol_id=symbol_id,
                symbol_name=name,
                period=TrendbarPeriod.from_value(tb.period).value,
                open=price_from_relative(tb.low + tb.deltaOpen, digits),
                high=price_from_relative(tb.low + tb.deltaHigh, digits),
                low=low,
                close=price_from_relative(tb.low + tb.deltaClose, digits),
                volume=volume_from_api(tb.volume),
                timestamp_ms=getattr(tb, "utcTimestampInMinutes", 0) * 60_000,
                account_id=account_id,
            )
            await self._emit(bar, account_id=account_id)
            await self._persist(bar)

    async def _on_depth_event(self, msg: Any) -> None:
        symbol_id = msg.symbolId
        account_id = getattr(msg, "ctidTraderAccountId", 0)
        digits = self._digits(symbol_id)
        event_ts = getattr(msg, "timestamp", 0)
        for quote in getattr(msg, "newQuotes", []):
            quote_id = getattr(quote, "id", 0)
            size = volume_from_api(getattr(quote, "size", 0))
            # ProtoOADepthQuote has bid and ask fields (mutually exclusive)
            bid_raw = getattr(quote, "bid", 0)
            ask_raw = getattr(quote, "ask", 0)
            if bid_raw != 0:
                q = DepthQuote(
                    quote_id=quote_id,
                    symbol_id=symbol_id,
                    type="BID",
                    price=price_from_relative(bid_raw, digits),
                    size=size,
                    account_id=account_id,
                    timestamp_ms=event_ts,
                )
                await self._emit(q, account_id=account_id)
            if ask_raw != 0:
                q = DepthQuote(
                    quote_id=quote_id,
                    symbol_id=symbol_id,
                    type="ASK",
                    price=price_from_relative(ask_raw, digits),
                    size=size,
                    account_id=account_id,
                    timestamp_ms=event_ts,
                )
                await self._emit(q, account_id=account_id)
        # Broadcast the raw deletion list for stateful order-book managers.
        for deleted_id in getattr(msg, "deletedQuotes", []):
            await self._emit(
                {"type": "DEPTH_DELETE", "symbol_id": symbol_id, "quote_id": deleted_id, "account_id": account_id},
                account_id=account_id,
            )

    async def _on_symbol_changed(self, msg: Any) -> None:
        # symbolId is a RepeatedField<int64> in ProtoOASymbolChangedEvent.
        for symbol_id in msg.symbolId:
            if symbol_id not in self._symbols:
                continue
            info = self._symbols[symbol_id]
            digits = getattr(msg, "digits", info.digits)
            if digits != info.digits:
                info.digits = digits
                info.pip_size = 10 ** (-digits)
            for attr_raw, attr_name in (
                ("minVolume", "min_volume"),
                ("stepVolume", "step_volume"),
                ("lotSize", "lot_size"),
                ("maxVolume", "max_volume"),
            ):
                raw = getattr(msg, attr_raw, 0)
                if raw:
                    setattr(info, attr_name, int(raw // 100))
            logger.info("Symbol %s metadata updated", info.name)

    async def _emit(self, event: Any, account_id: int = 0) -> None:
        """No-op placeholder: subclasses/connection layer can override."""
        pass

    async def _persist(self, event: Any) -> None:
        """Persist a market-data event directly to the tick store.

        The store's write path appends to an in-memory buffer synchronously
        and only dispatches to a background thread on flush thresholds, so
        this await is cheap and does not stall the event loop.
        """
        if isinstance(self._tick_store, NoOpTickStore):
            return
        try:
            if isinstance(event, SpotTick):
                await self._tick_store.store_tick(event)
            elif isinstance(event, Bar):
                await self._tick_store.store_bar(event)
            elif isinstance(event, DepthQuote):
                await self._tick_store.store_depth_quote(event)
        except Exception:
            logger.exception("Tick store failed for %s", type(event).__name__)

    # ── Re-subscription on reconnect ───────────────────────────────────────────

    async def replay_subscriptions(self, account_id: int) -> None:
        """Replay all active subscriptions after a transport reconnect."""
        spots = self._subscribed_spots.get(account_id, set())
        if spots:
            await self.subscribe_spots(account_id, list(spots), force=True)
        for symbol_id, periods in self._subscribed_bars.items():
            for period in periods:
                await self._replay_bar_subscription(account_id, symbol_id, period)
        depth_symbols = self._subscribed_depth.get(account_id, set())
        if depth_symbols:
            await self.subscribe_depth(
                account_id, list(depth_symbols), force=True
            )

    async def _replay_bar_subscription(
        self, account_id: int, symbol_id: int, period: str
    ) -> None:
        """Re-subscribe to live bars after reconnect (force, no dedup check)."""
        req = ProtoOASubscribeLiveTrendbarReq()
        req.ctidTraderAccountId = account_id
        req.symbolId = symbol_id
        req.period = TrendbarPeriod(period).to_proto()
        await self._proto.send_wait(req)
