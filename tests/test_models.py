"""Test domain models and serialization helpers."""

from __future__ import annotations

import pytest

from ctrader_openapi.common.models import (
    AccountState,
    ExecutionEvent,
    OrderRequest,
    SpotTick,
)
from ctrader_openapi.common.utils import (
    api_volume_to_lots,
    lots_to_api_volume,
    price_from_relative,
    price_to_relative,
    volume_from_api,
    volume_to_api,
)


class TestUtils:
    def test_price_round_trip(self):
        assert price_from_relative(123456, 5) == 1.23456
        assert price_to_relative(1.23456, 5) == 123456

    def test_volume_round_trip(self):
        assert volume_from_api(100) == 1.0
        assert volume_to_api(1.0) == 100

    def test_lots_to_api_volume(self):
        # VOLUME_SCALE = 100, so 0.01 lots * 100_000 * 100 = 100_000
        assert lots_to_api_volume(0.01, 100_000) == 100_000
        assert lots_to_api_volume(1.0, 100_000) == 10_000_000

    def test_api_volume_to_lots(self):
        assert api_volume_to_lots(100_000, 100_000) == 0.01
        assert api_volume_to_lots(10_000_000, 100_000) == 1.0

    def test_zero_lot_size(self):
        assert api_volume_to_lots(100_000, 0) == 0.0


class TestOrderRequest:
    def test_post_init_uppercases(self):
        req = OrderRequest(
            account_id=1,
            symbol_id=2,
            order_type="market",
            trade_side="buy",
            volume_lots=0.01,
        )
        assert req.order_type == "MARKET"
        assert req.trade_side == "BUY"


class TestAccountState:
    def test_total_exposure(self):
        s = AccountState(account_id=1)
        s.exposure = {1: 1.5, 2: -0.5}
        assert s.total_exposure_lots == 2.0

    def test_position_for_symbol(self):
        from ctrader_openapi.common.models import OpenPosition

        s = AccountState(account_id=1)
        s.positions[10] = OpenPosition(
            position_id=10,
            account_id=1,
            symbol_id=99,
            symbol_name="EURUSD",
            side="BUY",
            volume_lots=1.0,
            open_price=1.0,
        )
        assert s.position_for_symbol(99) is not None
        assert s.position_for_symbol(1) is None


class TestExecutionEvent:
    def test_defaults(self):
        ev = ExecutionEvent(event_type="FILLED", account_id=1)
        assert ev.volume_lots == 0.0
        assert ev.environment == "demo"
