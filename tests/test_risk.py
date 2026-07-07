"""Test risk management — pre-trade checks, circuit breaker, exposure tracking."""

from __future__ import annotations

import warnings

import pytest

from ctrader_openapi.client.risk import RiskConfig, RiskManager, RiskViolation
from ctrader_openapi.common.models import OrderRequest


class TestRiskManagerInit:
    def test_no_deprecation_warning(self):
        with warnings.catch_warnings(record=True) as w:
            warnings.simplefilter("always")
            RiskManager(RiskConfig(max_position_lots=5.0))
            deprecations = [x for x in w if issubclass(x.category, DeprecationWarning)]
        assert len(deprecations) == 0

    def test_default_config(self):
        rm = RiskManager()
        assert rm.config.max_position_lots == 10.0
        assert rm.config.max_open_positions == 20

    def test_custom_config(self):
        config = RiskConfig(
            max_position_lots=3.0,
            max_open_positions=5,
            max_daily_drawdown_pct=0.03,
        )
        rm = RiskManager(config)
        assert rm.config.max_position_lots == 3.0
        assert rm.config.max_open_positions == 5


class TestRiskChecks:
    def test_passes_under_limits(self):
        rm = RiskManager(RiskConfig(max_position_lots=5.0))
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=1.0,
        )
        rm.check(req)

    def test_rejects_excessive_order_volume(self):
        rm = RiskManager(RiskConfig(max_order_volume_lots=2.0))
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=5.0,
        )
        with pytest.raises(RiskViolation, match="Order volume"):
            rm.check(req)

    def test_rejects_excessive_position_size(self):
        rm = RiskManager(RiskConfig(max_position_lots=1.0))
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=2.0,
        )
        with pytest.raises(RiskViolation, match="max position size"):
            rm.check(req)

    def test_rejects_exceeding_open_positions(self):
        rm = RiskManager(RiskConfig(max_open_positions=1))
        rm._position_count = 1
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=0.01,
        )
        with pytest.raises(RiskViolation, match="open positions"):
            rm.check(req)

    def test_rejects_symbol_exposure(self):
        rm = RiskManager(RiskConfig(max_symbol_exposure_lots=3.0))
        rm._open_lots[1] = 2.0
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=2.0,
        )
        with pytest.raises(RiskViolation, match="Symbol exposure"):
            rm.check(req)

    def test_rejects_total_exposure(self):
        rm = RiskManager(RiskConfig(max_total_exposure_lots=10.0, max_symbol_exposure_lots=100.0))
        rm._open_lots[1] = 9.0
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=2.0,
        )
        with pytest.raises(RiskViolation, match="Total exposure"):
            rm.check(req)


class TestCircuitBreaker:
    def test_halts_after_consecutive_losses(self):
        rm = RiskManager(RiskConfig(circuit_breaker_losses=2))
        rm.record_fill(symbol_id=1, lots=1.0, side="BUY", pnl=-50)
        assert rm.is_halted is False
        rm.record_fill(symbol_id=2, lots=1.0, side="SELL", pnl=-30)
        assert rm.is_halted is True
        req = OrderRequest(
            account_id=1, symbol_id=1, order_type="MARKET",
            trade_side="BUY", volume_lots=0.01,
        )
        with pytest.raises(RiskViolation, match="Circuit breaker"):
            rm.check(req)

    def test_profit_resets_loss_counter(self):
        rm = RiskManager(RiskConfig(circuit_breaker_losses=5))
        rm.record_fill(symbol_id=1, lots=1.0, side="BUY", pnl=-50)
        rm.record_fill(symbol_id=2, lots=1.0, side="SELL", pnl=30)
        assert rm.is_halted is False
        rm.record_fill(symbol_id=3, lots=1.0, side="BUY", pnl=-50)
        assert rm.is_halted is False

    def test_reset_circuit_breaker(self):
        rm = RiskManager(RiskConfig(circuit_breaker_losses=1))
        rm.record_fill(symbol_id=1, lots=1.0, side="BUY", pnl=-50)
        assert rm.is_halted is True
        rm.reset_circuit_breaker()
        assert rm.is_halted is False


class TestDrawdown:
    def test_drawdown_check(self):
        rm = RiskManager(RiskConfig(max_daily_drawdown_pct=0.05))
        rm.set_initial_equity(10000)
        rm.record_fill(symbol_id=1, lots=1.0, side="BUY", pnl=-600)
        assert rm.is_halted is True

    def test_drawdown_no_halt_if_positive(self):
        rm = RiskManager(RiskConfig(max_daily_drawdown_pct=0.05))
        rm.set_initial_equity(10000)
        rm.record_fill(symbol_id=1, lots=1.0, side="BUY", pnl=100)
        assert rm.is_halted is False


class TestExposureTracking:
    def test_sync_positions(self):
        from ctrader_openapi.common.models import OpenPosition

        rm = RiskManager()
        rm.sync_positions([
            OpenPosition(
                position_id=1, account_id=1, symbol_id=1,
                symbol_name="EURUSD", side="BUY", volume_lots=1.5, open_price=1.0,
            ),
            OpenPosition(
                position_id=2, account_id=1, symbol_id=5,
                symbol_name="GBPUSD", side="SELL", volume_lots=0.5, open_price=1.3,
            ),
        ])
        assert rm.get_exposure(1) == 1.5
        assert rm.get_exposure(5) == -0.5
        assert rm.position_count == 2

    def test_record_fill_increases_exposure(self):
        rm = RiskManager()
        rm.record_fill(symbol_id=1, lots=2.0, side="BUY")
        assert rm.get_exposure(1) == 2.0
        assert rm.position_count == 1
        rm.record_fill(symbol_id=1, lots=1.0, side="SELL")
        assert rm.get_exposure(1) == 1.0

    def test_record_close_reduces_exposure(self):
        rm = RiskManager()
        rm.record_fill(symbol_id=1, lots=3.0, side="BUY")
        rm.record_close(symbol_id=1, lots=1.0)
        assert rm.get_exposure(1) == 2.0
        assert rm.position_count == 0

    def test_record_close_clears_zero(self):
        rm = RiskManager()
        rm.record_fill(symbol_id=1, lots=1.0, side="BUY")
        rm.record_close(symbol_id=1, lots=1.0)
        assert rm.get_exposure(1) == 0.0
