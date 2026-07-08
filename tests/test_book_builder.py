"""Tests for OrderBookBuilder — live order book reconstruction from depth deltas."""

from __future__ import annotations

import time

from ctrader_openapi.common.models import DepthQuote
from ctrader_openapi.market_data.book_builder import OrderBookBuilder


def _bid(quote_id: int, price: float, size: float, symbol_id: int = 1) -> DepthQuote:
    return DepthQuote(
        quote_id=quote_id, symbol_id=symbol_id, type="BID",
        price=price, size=size, account_id=0,
        timestamp_ms=1_700_000_000_000,
    )


def _ask(quote_id: int, price: float, size: float, symbol_id: int = 1) -> DepthQuote:
    return DepthQuote(
        quote_id=quote_id, symbol_id=symbol_id, type="ASK",
        price=price, size=size, account_id=0,
        timestamp_ms=1_700_000_000_000,
    )


class TestOrderBookBuilder:
    def test_empty_book(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        snap = bb.snapshot(int(time.time() * 1000))
        assert snap.bids == []
        assert snap.asks == []
        assert snap.spread == 0.0
        assert snap.mid == 0.0
        assert snap.depth_levels == 0
        assert bb.best_bid == 0.0
        assert bb.best_ask == 0.0

    def test_single_bid_and_ask(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        bb.apply_event(_bid(1, 1.08500, 100_000.0))
        bb.apply_event(_ask(2, 1.08520, 120_000.0))

        assert bb.best_bid == 1.08500
        assert bb.best_ask == 1.08520
        assert abs(bb.spread - 0.00020) < 1e-9
        assert abs(bb.mid_price - 1.08510) < 1e-9

    def test_multiple_levels_sorted(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        # Add bids in random order
        bb.apply_event(_bid(1, 1.08490, 150_000.0))
        bb.apply_event(_bid(2, 1.08500, 100_000.0))
        bb.apply_event(_bid(3, 1.08480, 200_000.0))
        # Add asks in random order
        bb.apply_event(_ask(4, 1.08530, 120_000.0))
        bb.apply_event(_ask(5, 1.08520, 80_000.0))
        bb.apply_event(_ask(6, 1.08540, 90_000.0))

        snap = bb.snapshot(int(time.time() * 1000))
        # Bids sorted descending by price
        assert snap.bids[0][0] == 1.08500
        assert snap.bids[1][0] == 1.08490
        assert snap.bids[2][0] == 1.08480
        # Asks sorted ascending by price
        assert snap.asks[0][0] == 1.08520
        assert snap.asks[1][0] == 1.08530
        assert snap.asks[2][0] == 1.08540
        assert snap.depth_levels == 3

    def test_upsert_updates_existing_quote(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        bb.apply_event(_bid(1, 1.08500, 100_000.0))
        # Update same quote_id with new price/size
        bb.apply_event(_bid(1, 1.08510, 200_000.0))

        snap = bb.snapshot(int(time.time() * 1000))
        assert len(snap.bids) == 1
        assert snap.bids[0] == (1.08510, 200_000.0)

    def test_delete_via_zero_size(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        bb.apply_event(_bid(1, 1.08500, 100_000.0))
        bb.apply_event(_bid(2, 1.08490, 150_000.0))
        # Delete quote 1 by applying zero size
        bb.apply_event(_bid(1, 1.08500, 0.0))

        snap = bb.snapshot(int(time.time() * 1000))
        assert len(snap.bids) == 1
        assert snap.bids[0][0] == 1.08490

    def test_delete_via_dict_event(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        bb.apply_event(_bid(1, 1.08500, 100_000.0))
        bb.apply_event(_ask(2, 1.08520, 120_000.0))
        # Delete via dict (DEPTH_DELETE event from market.py)
        bb.apply_event({"type": "DEPTH_DELETE", "symbol_id": 1, "quote_id": 1, "account_id": 0})

        snap = bb.snapshot(int(time.time() * 1000))
        assert len(snap.bids) == 0
        assert len(snap.asks) == 1

    def test_snapshot_volumes_and_imbalance(self) -> None:
        bb = OrderBookBuilder(symbol_id=1)
        bb.apply_event(_bid(1, 1.08500, 100_000.0))
        bb.apply_event(_bid(2, 1.08490, 200_000.0))
        bb.apply_event(_ask(3, 1.08520, 50_000.0))

        snap = bb.snapshot(int(time.time() * 1000))
        assert snap.total_bid_volume == 300_000.0
        assert snap.total_ask_volume == 50_000.0
        # imbalance = (bid - ask) / (bid + ask) = 250000/350000
        expected = (300_000 - 50_000) / (300_000 + 50_000)
        assert abs(snap.imbalance - expected) < 1e-9

    def test_max_levels_enforcement(self) -> None:
        bb = OrderBookBuilder(symbol_id=1, max_levels=2)
        for i in range(5):
            bb.apply_event(_bid(i, 1.08500 - i * 0.0001, 100_000.0))
        for i in range(5, 10):
            bb.apply_event(_ask(i, 1.08520 + (i - 5) * 0.0001, 100_000.0))

        snap = bb.snapshot(int(time.time() * 1000))
        assert len(snap.bids) <= 2
        assert len(snap.asks) <= 2

    def test_snapshot_timestamp_and_symbol(self) -> None:
        bb = OrderBookBuilder(symbol_id=42)
        bb.apply_event(_bid(1, 1.08500, 100_000.0))
        ts = 1_700_000_000_000
        snap = bb.snapshot(ts, account_id=99)
        assert snap.symbol_id == 42
        assert snap.timestamp_ms == ts
        assert snap.account_id == 99
