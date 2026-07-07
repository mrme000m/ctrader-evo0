"""Convenience wrappers around cTrader protobuf enums.

These helpers avoid repeated dynamic imports and provide safe name↔value
conversion with graceful fallbacks for unknown enum values.
"""

from __future__ import annotations

from enum import Enum

from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
    ProtoOADealStatus,
    ProtoOAExecutionType,
    ProtoOAOrderStatus,
    ProtoOAOrderTriggerMethod,
    ProtoOAOrderType,
    ProtoOAQuoteType,
    ProtoOATimeInForce,
    ProtoOATradeSide,
    ProtoOATrendbarPeriod,
)


class TransportMode(Enum):
    """Supported underlying transport modes."""

    TCP = "tcp"
    WS = "ws"


class OrderType(Enum):
    """Maps user-facing order type names to ProtoOAOrderType values."""

    MARKET = "MARKET"
    LIMIT = "LIMIT"
    STOP = "STOP"
    STOP_LOSS_TAKE_PROFIT = "STOP_LOSS_TAKE_PROFIT"
    STOP_LIMIT = "STOP_LIMIT"
    MARKET_RANGE = "MARKET_RANGE"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> OrderType:
        try:
            name = ProtoOAOrderType.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN

    def to_proto(self) -> int:
        return int(ProtoOAOrderType.Value(self.value))


class OrderSide(Enum):
    """Human-readable trade side values."""

    BUY = "BUY"
    SELL = "SELL"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> OrderSide:
        try:
            name = ProtoOATradeSide.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN

    def to_proto(self) -> int:
        return int(ProtoOATradeSide.Value(self.value))


class TimeInForce(Enum):
    """Maps common TIF abbreviations to ProtoOATimeInForce values."""

    GTC = "GOOD_TILL_CANCEL"
    DAY = "GOOD_TILL_DATE"
    IOC = "IMMEDIATE_OR_CANCEL"
    FOK = "FILL_OR_KILL"
    MOO = "MARKET_ON_OPEN"
    GOOD_TILL_CANCEL = "GOOD_TILL_CANCEL"
    GOOD_TILL_DATE = "GOOD_TILL_DATE"
    FILL_OR_KILL = "FILL_OR_KILL"
    IMMEDIATE_OR_CANCEL = "IMMEDIATE_OR_CANCEL"
    MARKET_ON_OPEN = "MARKET_ON_OPEN"

    @classmethod
    def resolve(cls, value: str | None) -> TimeInForce:
        """Resolve a short or full TIF name into a member."""
        if value is None:
            return cls.IMMEDIATE_OR_CANCEL
        upper = value.upper()
        mapping = {
            "GTC": cls.GTC,
            "DAY": cls.DAY,
            "IOC": cls.IOC,
            "FOK": cls.FOK,
            "MOO": cls.MOO,
        }
        if upper in mapping:
            return mapping[upper]
        try:
            return cls[upper]
        except KeyError:
            return cls.IMMEDIATE_OR_CANCEL

    def to_proto(self) -> int:
        # UNKNOWN is not a valid protobuf value; callers should never invoke it.
        return int(ProtoOATimeInForce.Value(self.value))


class OrderStatus(Enum):
    """ProtoOAOrderStatus values rendered as readable status strings."""

    ACCEPTED = "ACCEPTED"
    FILLED = "FILLED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> OrderStatus:
        try:
            name = ProtoOAOrderStatus.Name(code).removeprefix("ORDER_STATUS_")
            return cls[name]
        except Exception:
            return cls.UNKNOWN

    def to_proto(self) -> int:
        return int(ProtoOAOrderStatus.Value(f"ORDER_STATUS_{self.value}"))


class ExecutionType(Enum):
    """ProtoOAExecutionType values."""

    ORDER_ACCEPTED = "ORDER_ACCEPTED"
    ORDER_FILLED = "ORDER_FILLED"
    ORDER_REPLACED = "ORDER_REPLACED"
    ORDER_CANCELLED = "ORDER_CANCELLED"
    ORDER_EXPIRED = "ORDER_EXPIRED"
    ORDER_REJECTED = "ORDER_REJECTED"
    ORDER_CANCEL_REJECTED = "ORDER_CANCEL_REJECTED"
    ORDER_PARTIAL_FILL = "ORDER_PARTIAL_FILL"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> ExecutionType:
        try:
            name = ProtoOAExecutionType.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN


class DealStatus(Enum):
    """ProtoOADealStatus values."""

    FILLED = "FILLED"
    PARTIALLY_FILLED = "PARTIALLY_FILLED"
    REJECTED = "REJECTED"
    INTERNALLY_REJECTED = "INTERNALLY_REJECTED"
    ERROR = "ERROR"
    MISSED = "MISSED"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> DealStatus:
        try:
            name = ProtoOADealStatus.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN

    def to_proto(self) -> int:
        return int(ProtoOADealStatus.Value(self.value))


class QuoteType(Enum):
    """ProtoOAQuoteType values for historical tick data requests."""

    BID = "BID"
    ASK = "ASK"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> QuoteType:
        try:
            name = ProtoOAQuoteType.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN

    def to_proto(self) -> int:
        return int(ProtoOAQuoteType.Value(self.value))


class StopTriggerMethod(Enum):
    """ProtoOAOrderTriggerMethod values."""

    TRADE = "TRADE"
    OPPOSITE = "OPPOSITE"
    DOUBLE_TRADE = "DOUBLE_TRADE"
    DOUBLE_OPPOSITE = "DOUBLE_OPPOSITE"
    UNKNOWN = "UNKNOWN"

    @classmethod
    def from_value(cls, code: int) -> StopTriggerMethod:
        try:
            name = ProtoOAOrderTriggerMethod.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN

    def to_proto(self) -> int:
        return int(ProtoOAOrderTriggerMethod.Value(self.value))


class TrendbarPeriod(Enum):
    """cTrader trendbar periods mapped to human timeframe strings."""

    M1 = "M1"
    M2 = "M2"
    M3 = "M3"
    M4 = "M4"
    M5 = "M5"
    M10 = "M10"
    M15 = "M15"
    M30 = "M30"
    H1 = "H1"
    H2 = "H2"
    H3 = "H3"
    H4 = "H4"
    H6 = "H6"
    H8 = "H8"
    H12 = "H12"
    D1 = "D1"
    W1 = "W1"
    MN1 = "MN1"
    UNKNOWN = "UNKNOWN"

    def to_proto(self) -> int:
        return int(ProtoOATrendbarPeriod.Value(self.value))

    @classmethod
    def from_value(cls, code: int) -> TrendbarPeriod:
        try:
            name = ProtoOATrendbarPeriod.Name(code)
            return cls[name]
        except Exception:
            return cls.UNKNOWN
