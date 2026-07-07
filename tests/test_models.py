"""Test domain models and serialization helpers."""

from __future__ import annotations

import pytest

from ctrader_openapi.common.models import (
    AccountState,
    AssetClass,
    AssetInfo,
    CashFlowEntry,
    ConversionSymbol,
    CtidProfile,
    DealEntry,
    DynamicLeverageInfo,
    ExecutionEvent,
    ExpectedMargin,
    MarginCallThreshold,
    OrderEntry,
    OrderRequest,
    PositionUnrealizedPnL,
    SymbolCategory,
)
from ctrader_openapi.common.utils import (
    api_volume_to_lots,
    calculate_position_size,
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
        assert lots_to_api_volume(0.01, 100_000) == 100_000
        assert lots_to_api_volume(1.0, 100_000) == 10_000_000

    def test_api_volume_to_lots(self):
        assert api_volume_to_lots(100_000, 100_000) == 0.01
        assert api_volume_to_lots(10_000_000, 100_000) == 1.0

    def test_zero_lot_size(self):
        assert api_volume_to_lots(100_000, 0) == 0.0


class TestPositionSizing:
    def test_basic_risk_calculation(self):
        lots = calculate_position_size(10000, 0.01, 20)
        assert lots == 0.5

    def test_higher_risk(self):
        lots = calculate_position_size(10000, 0.02, 20)
        assert lots == 1.0

    def test_wider_stop_reduces_size(self):
        lots = calculate_position_size(10000, 0.01, 40)
        assert lots == 0.25

    def test_clamped_to_min(self):
        lots = calculate_position_size(100, 0.01, 20, min_lots=0.01)
        assert lots == 0.01

    def test_clamped_to_max(self):
        lots = calculate_position_size(1_000_000, 0.1, 20, max_lots=100)
        assert lots == 100.0

    def test_zero_stop_loss_returns_min(self):
        lots = calculate_position_size(10000, 0.01, 0, min_lots=0.01)
        assert lots == 0.01

    def test_custom_pip_value(self):
        lots = calculate_position_size(10000, 0.01, 20, pip_value=0.10)
        assert lots == 50.0

    def test_rounds_to_step(self):
        lots = calculate_position_size(10000, 0.015, 22, lot_step=0.01)
        assert lots == 0.68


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


class TestDomainModels:
    def test_asset_info(self):
        a = AssetInfo(asset_id=1, name="EUR", display_name="Euro")
        assert a.asset_id == 1
        assert a.name == "EUR"
        assert a.display_name == "Euro"

    def test_asset_class(self):
        ac = AssetClass(id=1, name="forex")
        assert ac.id == 1
        assert ac.name == "forex"

    def test_symbol_category(self):
        sc = SymbolCategory(id=5, name="Majors", is_default=True)
        assert sc.id == 5
        assert sc.name == "Majors"
        assert sc.is_default is True

    def test_conversion_symbol(self):
        cs = ConversionSymbol(symbol_id=1, symbol_name="EURUSD")
        assert cs.symbol_id == 1
        assert cs.symbol_name == "EURUSD"

    def test_expected_margin(self):
        em = ExpectedMargin(volume=10000, buy_margin=100.0, sell_margin=105.0)
        assert em.volume == 10000
        assert em.buy_margin == 100.0
        assert em.sell_margin == 105.0

    def test_position_unrealized_pnl(self):
        pnl = PositionUnrealizedPnL(position_id=42, gross_pnl=150.0, net_pnl=147.0)
        assert pnl.position_id == 42
        assert pnl.gross_pnl == 150.0
        assert pnl.net_pnl == 147.0


class TestQueryResultModels:
    def test_cash_flow_entry(self):
        e = CashFlowEntry(
            operation_type="DEPOSIT", amount=1000.0,
            balance_after=5000.0, timestamp_ms=1700000000000,
            operation_id=1,
        )
        assert e.operation_type == "DEPOSIT"
        assert e.amount == 1000.0
        assert e.balance_after == 5000.0

    def test_deal_entry(self):
        d = DealEntry(
            deal_id=100, position_id=10, symbol_id=1,
            side="BUY", volume_lots=0.1, execution_price=1.0500,
            timestamp_ms=1700000000000, commission=5.0, swap=0.5, profit=50.0,
        )
        assert d.deal_id == 100
        assert d.profit == 50.0

    def test_order_entry(self):
        o = OrderEntry(
            order_id=200, symbol_id=1, side="SELL",
            order_type="LIMIT", volume_lots=0.1,
            limit_price=1.0600, stop_loss=1.0650, take_profit=1.0550,
        )
        assert o.order_id == 200
        assert o.order_type == "LIMIT"
        assert o.limit_price == 1.0600

    def test_margin_call_threshold(self):
        mc = MarginCallThreshold(
            margin_call_type="MARGIN_CALL", margin_level_threshold=50.0,
            utc_last_update_timestamp=1700000000000,
        )
        assert mc.margin_call_type == "MARGIN_CALL"
        assert mc.margin_level_threshold == 50.0

    def test_dynamic_leverage_info(self):
        dl = DynamicLeverageInfo(
            leverage_id=1, title="Standard",
            tiers=[{"volume": 100000, "leverage": 100.0}],
        )
        assert dl.leverage_id == 1
        assert len(dl.tiers) == 1

    def test_ctid_profile(self):
        p = CtidProfile(
            ctid_trader_account_id=123,
            first_name="John", last_name="Doe",
            email="john@example.com", country="US",
        )
        assert p.ctid_trader_account_id == 123
        assert p.first_name == "John"
