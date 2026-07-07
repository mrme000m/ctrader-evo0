"""Pure helper functions for protobuf message extraction."""

from __future__ import annotations

from typing import Any

from ctrader_openapi.common.enums import OrderSide, OrderType


def _symbol_id_from(obj: Any) -> int | None:
    """Return symbolId from a protobuf order/position/deal, including tradeData."""
    if obj is None:
        return None
    sid = getattr(obj, "symbolId", None)
    if sid is not None:
        return sid
    td = getattr(obj, "tradeData", None)
    return getattr(td, "symbolId", None) if td else None


def _side_value(raw: Any) -> str:
    """Normalize a trade side enum value/name to BUY/SELL/UNKNOWN."""
    if isinstance(raw, str):
        return raw.upper() if raw.upper() in ("BUY", "SELL") else OrderSide.UNKNOWN.value
    return OrderSide.from_value(raw or 0).value


def _side_from(obj: Any) -> str | None:
    """Return the trade side from a protobuf object (top-level or tradeData)."""
    if obj is None:
        return None
    raw = getattr(obj, "tradeSide", None)
    if raw is None:
        td = getattr(obj, "tradeData", None)
        raw = getattr(td, "tradeSide", None) if td else None
    return _side_value(raw) if raw is not None else None


def _volume_from(obj: Any) -> int:
    """Return volume from a protobuf object, preferring tradeData.volume."""
    if obj is None:
        return 0
    td = getattr(obj, "tradeData", None)
    return getattr(td, "volume", 0) if td else getattr(obj, "volume", 0)


def _order_type_value(raw: Any) -> str | None:
    """Normalize an order type enum value/name to a string."""
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw.upper()
    return OrderType.from_value(raw or 0).value


def _env_name(use_live: bool) -> str:
    return "live" if use_live else "demo"


def _money_divisor(money_digits: int) -> float:
    return 10 ** money_digits if money_digits else 1.0
