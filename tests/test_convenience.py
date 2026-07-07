"""Tests for the convenience layer (TradingAccount)."""

from __future__ import annotations

import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from ctrader_openapi.convenience.account import TradingAccount
from ctrader_openapi.common.models import OrderRequest


class TestTradingAccountSymbolResolution:
    def test_resolve_symbol_by_int(self):
        hub = MagicMock()
        acct = TradingAccount(hub, 123)
        assert acct.resolve_symbol(1) == 1

    def test_resolve_symbol_by_name_found(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        assert acct.resolve_symbol("EURUSD") == 1

    def test_resolve_symbol_not_found_raises(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.market_data.resolve_symbol.return_value = None
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        with pytest.raises(ValueError, match="EURUSD"):
            acct.resolve_symbol("EURUSD")


class TestMarketOrders:
    async def test_market_buy_constructs_correct_request(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.market_buy("EURUSD", 0.1, sl=1.0500, tp=1.0600)

        conn.execution.submit.assert_called_once()
        req = conn.execution.submit.call_args[0][0]
        assert isinstance(req, OrderRequest)
        assert req.account_id == 123
        assert req.symbol_id == 1
        assert req.order_type == "MARKET"
        assert req.trade_side == "BUY"
        assert req.volume_lots == 0.1
        assert req.stop_loss == 1.0500
        assert req.take_profit == 1.0600

    async def test_market_sell_constructs_correct_request(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.market_sell("EURUSD", 0.5, sl_pips=20, tp_pips=50)

        conn.execution.submit.assert_called_once()
        req = conn.execution.submit.call_args[0][0]
        assert req.trade_side == "SELL"
        assert req.volume_lots == 0.5
        assert req.relative_stop_loss == 20
        assert req.relative_take_profit == 50


class TestLimitOrders:
    async def test_limit_buy(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.limit_buy("EURUSD", 0.1, price=1.0500, sl=1.0450, tp=1.0600, tif="GTC")

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "LIMIT"
        assert req.trade_side == "BUY"
        assert req.limit_price == 1.0500
        assert req.stop_loss == 1.0450
        assert req.take_profit == 1.0600
        assert req.time_in_force == "GTC"

    async def test_limit_sell(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.limit_sell("EURUSD", 0.2, price=1.0600)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "LIMIT"
        assert req.trade_side == "SELL"
        assert req.limit_price == 1.0600


class TestStopOrders:
    async def test_stop_buy(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.stop_buy("EURUSD", 0.1, price=1.0600)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "STOP"
        assert req.trade_side == "BUY"
        assert req.stop_price == 1.0600

    async def test_stop_sell(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.stop_sell("EURUSD", 0.1, price=1.0500)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "STOP"
        assert req.trade_side == "SELL"
        assert req.stop_price == 1.0500


class TestStopLimitOrders:
    async def test_stop_limit_buy(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.stop_limit_buy("EURUSD", 0.1, stop_price=1.0600, limit_price=1.0610)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "STOP_LIMIT"
        assert req.trade_side == "BUY"
        assert req.stop_price == 1.0600
        assert req.limit_price == 1.0610


class TestMarketRangeOrders:
    async def test_market_range_buy(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.market_range_buy("EURUSD", 0.1, max_slippage_pips=5)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "MARKET_RANGE"
        assert req.trade_side == "BUY"
        assert req.slippage_in_points == 5

    async def test_market_range_sell_with_base_slippage(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.market_range_sell("EURUSD", 0.1, base_slippage_price=1.0500)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "MARKET_RANGE"
        assert req.trade_side == "SELL"
        assert req.base_slippage_price == 1.0500


class TestOcoBracket:
    async def test_oco_bracket_buy(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        result = await acct.oco_bracket(
            "EURUSD", entry_price=1.0500,
            stop_price=1.0450, limit_price=1.0600,
            lots=0.1, side="BUY",
        )

        assert "stop" in result
        assert "limit" in result
        assert conn.execution.submit.call_count == 2

        # First call = stop order
        stop_req = conn.execution.submit.call_args_list[0][0][0]
        assert stop_req.order_type == "STOP"
        assert stop_req.stop_price == 1.0450

        # Second call = limit order
        limit_req = conn.execution.submit.call_args_list[1][0][0]
        assert limit_req.order_type == "LIMIT"
        assert limit_req.limit_price == 1.0600


class TestHedgeOrders:
    async def test_hedge_buy(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.hedge_buy("EURUSD", 0.1, sl=1.0500)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "MARKET"
        assert req.trade_side == "BUY"
        assert req.stop_loss == 1.0500

    async def test_hedge_sell(self):
        hub = MagicMock()
        conn = MagicMock()
        conn.execution.submit = AsyncMock()
        conn.market_data.resolve_symbol.return_value = 1
        hub.get_connection.return_value = conn

        acct = TradingAccount(hub, 123)
        await acct.hedge_sell("EURUSD", 0.2)

        req = conn.execution.submit.call_args[0][0]
        assert req.order_type == "MARKET"
        assert req.trade_side == "SELL"
        assert req.volume_lots == 0.2


class TestPositionManagement:
    async def test_close_position(self):
        hub = MagicMock()
        hub.close_position = AsyncMock()

        acct = TradingAccount(hub, 123)
        acct.resolve_symbol = MagicMock(return_value=1)

        await acct.close_position(42, "EURUSD")
        hub.close_position.assert_called_once_with(123, 42, 1, None, False)

    async def test_cancel_order(self):
        hub = MagicMock()
        hub.cancel_order = AsyncMock()

        acct = TradingAccount(hub, 123)
        await acct.cancel_order(999)
        hub.cancel_order.assert_called_once_with(123, 999, False)