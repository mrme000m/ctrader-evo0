"""Encoding / decoding helpers that mirror cTrader protobuf conventions.

Cheat sheet
-----------
- Spot prices: integer relative values scaled by 100_000.
- Volume (orders, positions, lot size, min/step): integer scaled by 100.
- Order absolute prices (limit, stop, SL, TP): float as-is.
- Relative protections (relativeStopLoss / relativeTakeProfit): integer scaled
  by 100_000 as a price distance.
"""

from __future__ import annotations

from .constants import PRICE_SCALE, VOLUME_SCALE


def price_from_relative(raw: int | None, digits: int) -> float | None:
    """Convert a protobuf relative price integer to a float."""
    if raw is None:
        return None
    return round(raw / PRICE_SCALE, digits)


def price_to_relative(price: float | None, digits: int) -> int | None:
    """Convert a float price to protobuf relative price integer."""
    if price is None:
        return None
    return int(round(price * PRICE_SCALE))


def relative_price_to_float(raw: int | None) -> float | None:
    """Decode a relative price distance (e.g. for relative SL/TP)."""
    if raw is None:
        return None
    return raw / PRICE_SCALE


def volume_from_api(raw: int | None) -> float:
    """Convert a protobuf volume integer to real base-currency units."""
    if raw is None:
        return 0.0
    return raw / VOLUME_SCALE


def volume_to_api(volume_units: float) -> int:
    """Convert real base-currency units to protobuf volume integer."""
    return int(round(volume_units * VOLUME_SCALE))


def lots_to_api_volume(lots: float, lot_size: int) -> int:
    """Convert human lot size into the integer volume cTrader expects.

    Args:
        lots: Number of lots, e.g. ``0.01``.
        lot_size: Real units in one lot, e.g. ``100_000`` for EURUSD.
    """
    return int(round(lots * lot_size * VOLUME_SCALE))


def api_volume_to_lots(volume_raw: int, lot_size: int) -> float:
    """Convert a cTrader volume integer back to lots.

    Args:
        volume_raw: Integer volume from protobuf (hundredths of a unit).
        lot_size: Real units in one lot.
    """
    if not lot_size:
        return 0.0
    return round(volume_raw / (lot_size * VOLUME_SCALE), 6)


def calculate_position_size(
    account_equity: float,
    risk_pct: float,
    stop_loss_pips: float,
    pip_value: float = 10.0,
    min_lots: float = 0.01,
    max_lots: float = 100.0,
    lot_step: float = 0.01,
) -> float:
    """Calculate position size in lots based on risk percentage.

    Standard formula: lots = (equity * risk_pct) / (stop_loss_pips * pip_value)

    Args:
        account_equity: Current account equity in deposit currency.
        risk_pct: Risk as decimal, e.g. ``0.01`` for 1%.
        stop_loss_pips: Stop-loss distance in pips (e.g. 20 for 20 pips).
        pip_value: Value of one pip per standard lot (default 10 for USD pairs).
        min_lots: Minimum lot size to return.
        max_lots: Maximum lot size to cap at.
        lot_step: Step size for rounding (e.g. 0.01).

    Returns:
        Lot size rounded to ``lot_step`` and clamped to ``[min_lots, max_lots]``.
    """
    if stop_loss_pips <= 0:
        return min_lots
    risk_amount = account_equity * risk_pct
    lots = risk_amount / (stop_loss_pips * pip_value)
    lots = max(min_lots, min(max_lots, lots))
    return round(lots / lot_step) * lot_step
