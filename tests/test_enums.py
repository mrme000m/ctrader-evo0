"""Test enum wrappers."""

from __future__ import annotations

import pytest

from ctrader_openapi.common.enums import (
    DealStatus,
    ExecutionType,
    OrderSide,
    OrderStatus,
    OrderType,
    TimeInForce,
    TrendbarPeriod,
)


class TestOrderType:
    def test_market(self):
        assert OrderType("MARKET").to_proto() == 1
        assert OrderType.from_value(1).value == "MARKET"

    def test_unknown(self):
        assert OrderType.from_value(999).value == "UNKNOWN"


class TestOrderSide:
    def test_buy_sell(self):
        assert OrderSide.BUY.to_proto() == 1
        assert OrderSide.SELL.to_proto() == 2


class TestTimeInForce:
    def test_resolve_shortcuts(self):
        assert TimeInForce.resolve("GTC").value == "GOOD_TILL_CANCEL"
        assert TimeInForce.resolve("IOC").value == "IMMEDIATE_OR_CANCEL"
        assert TimeInForce.resolve(None).value == "IMMEDIATE_OR_CANCEL"

    def test_full_names(self):
        assert TimeInForce.resolve("FILL_OR_KILL").value == "FILL_OR_KILL"


class TestTrendbarPeriod:
    def test_to_proto(self):
        assert TrendbarPeriod.M1.to_proto() == 1
        assert TrendbarPeriod.H1.to_proto() == 9

    def test_from_value(self):
        assert TrendbarPeriod.from_value(1).value == "M1"


class TestExecutionType:
    def test_from_value(self):
        assert ExecutionType.from_value(2).value == "ORDER_ACCEPTED"


class TestDealStatus:
    def test_from_value(self):
        assert DealStatus.from_value(2).value == "FILLED"
