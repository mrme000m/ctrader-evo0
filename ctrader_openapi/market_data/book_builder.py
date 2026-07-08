"""Order book reconstruction from depth events."""

from __future__ import annotations

from ctrader_openapi.common.models import DepthQuote
from ctrader_openapi.market_data.models import BookSnapshot


class OrderBookBuilder:
    """Incremental order book builder for a single symbol."""

    def __init__(self, symbol_id: int, max_levels: int = 50) -> None:
        self.symbol_id = symbol_id
        self.max_levels = max_levels
        self._bids: dict[int, dict] = {}  # quote_id -> dict
        self._asks: dict[int, dict] = {}

    def apply_event(self, event: DepthQuote | dict) -> None:
        """Apply a depth event (UPSERT or DELETE).

        Accepts :class:`DepthQuote` or a raw dict.  A zero-size event
        or a dict with ``type == "DEPTH_DELETE"`` removes the quote.
        """
        if isinstance(event, dict):
            if event.get("type") == "DEPTH_DELETE":
                self.apply_delete(int(event["quote_id"]))
                return
            quote_id = int(event["quote_id"])
            side = str(event.get("type", event.get("side", ""))).upper()
            price = float(event["price"])
            size = float(event["size"])
        else:
            quote_id = int(event.quote_id)
            side = event.type.upper()
            price = float(event.price)
            size = float(event.size)

        if size <= 0:
            self.apply_delete(quote_id)
            return

        data = {"quote_id": quote_id, "price": price, "size": size}
        if side == "BID":
            self._bids[quote_id] = data
        else:
            self._asks[quote_id] = data

    def apply_delete(self, quote_id: int) -> None:
        """Remove a level by quote_id."""
        self._bids.pop(quote_id, None)
        self._asks.pop(quote_id, None)

    def snapshot(self, timestamp_ms: int, account_id: int = 0) -> BookSnapshot:
        """Build a BookSnapshot from current book state."""
        bids = sorted(
            ((d["price"], d["size"]) for d in self._bids.values()),
            key=lambda x: x[0],
            reverse=True,
        )[: self.max_levels]
        asks = sorted(
            ((d["price"], d["size"]) for d in self._asks.values()),
            key=lambda x: x[0],
        )[: self.max_levels]
        best_bid = bids[0][0] if bids else 0.0
        best_ask = asks[0][0] if asks else 0.0
        spread = best_ask - best_bid if best_ask and best_bid else 0.0
        mid = (best_bid + best_ask) / 2 if best_bid and best_ask else 0.0
        total_bid = sum(s for _, s in bids)
        total_ask = sum(s for _, s in asks)
        denom = total_bid + total_ask
        imbalance = (total_bid - total_ask) / denom if denom else 0.0
        return BookSnapshot(
            symbol_id=self.symbol_id,
            timestamp_ms=timestamp_ms,
            bids=bids,
            asks=asks,
            spread=spread,
            mid=mid,
            depth_levels=max(len(bids), len(asks)),
            total_bid_volume=total_bid,
            total_ask_volume=total_ask,
            imbalance=imbalance,
            account_id=account_id,
        )

    @property
    def best_bid(self) -> float:
        if not self._bids:
            return 0.0
        return float(max(d["price"] for d in self._bids.values()))

    @property
    def best_ask(self) -> float:
        if not self._asks:
            return 0.0
        return float(min(d["price"] for d in self._asks.values()))

    @property
    def spread(self) -> float:
        ba = self.best_ask
        bb = self.best_bid
        return ba - bb if ba and bb else 0.0

    @property
    def mid_price(self) -> float:
        ba = self.best_ask
        bb = self.best_bid
        return (ba + bb) / 2 if ba and bb else 0.0

    @property
    def imbalance(self) -> float:
        total_bid = sum(d["size"] for d in self._bids.values())
        total_ask = sum(d["size"] for d in self._asks.values())
        denom = total_bid + total_ask
        return (total_bid - total_ask) / denom if denom else 0.0
