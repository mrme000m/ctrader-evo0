"""Utilities for aggregating ticks and bars into OHLCV bars."""

from __future__ import annotations

from collections import defaultdict

from ctrader_openapi.common.models import Bar, SpotTick

_PERIOD_SECONDS: dict[str, int] = {
    "S1": 1,
    "S5": 5,
    "S10": 10,
    "S15": 15,
    "S30": 30,
    "M1": 60,
    "M2": 120,
    "M3": 180,
    "M4": 240,
    "M5": 300,
    "M10": 600,
    "M15": 900,
    "M30": 1800,
    "H1": 3600,
    "H2": 7200,
    "H3": 10800,
    "H4": 14400,
    "H6": 21600,
    "H8": 28800,
    "H12": 43200,
    "D1": 86_400,
    "W1": 604_800,
    "MN1": 2_592_000,
}


def period_to_seconds(period: str) -> int:
    """Return the length of ``period`` in seconds.

    Supported formats: ``M1``, ``H1``, ``D1``, ``W1`` and common intrabar
    intervals.  The special value ``T`` or ``TICK`` returns 0 (no grouping).
    """
    period = period.upper()
    if period in ("T", "TICK"):
        return 0
    if period in _PERIOD_SECONDS:
        return _PERIOD_SECONDS[period]
    # Accept numeric seconds directly, e.g. "60" -> 60.
    try:
        return int(period)
    except ValueError as exc:
        raise ValueError(f"Unknown period: {period}") from exc


def _bar_start(timestamp_ms: int, period_seconds: int) -> int:
    """Floor ``timestamp_ms`` to the start of the containing bar."""
    if period_seconds <= 0:
        return timestamp_ms
    seconds = timestamp_ms // 1000
    return (seconds // period_seconds) * period_seconds * 1000


def aggregate_ticks_to_bars(
    ticks: list[SpotTick],
    period: str,
    symbol_id: int | None = None,
    account_id: int | None = None,
) -> list[Bar]:
    """Build OHLCV bars from a list of ticks.

    Parameters
    ----------
    ticks:
        Spot ticks ordered by time.  They do not need to be contiguous.
    period:
        Target bar period, e.g. ``"M1"``.
    symbol_id:
        Optional override for the output bar symbol.  If ``None``, the symbol
        is taken from the first tick.
    account_id:
        Optional override for the output bar account.  If ``None``, the account
        is taken from the first tick.

    Returns
    -------
    Sorted list of completed bars.
    """
    period_seconds = period_to_seconds(period)

    if not ticks:
        return []
    groups: dict[int, list[SpotTick]] = defaultdict(list)
    for tick in ticks:
        groups[_bar_start(tick.timestamp_ms, period_seconds)].append(tick)

    bars: list[Bar] = []
    first_tick = ticks[0]
    sym_id = symbol_id if symbol_id is not None else first_tick.symbol_id
    acc_id = account_id if account_id is not None else first_tick.account_id
    symbol_name = first_tick.symbol_name or str(sym_id)

    for ts in sorted(groups):
        bucket = groups[ts]
        prices = []
        for tick in bucket:
            prices.append(tick.bid)
            prices.append(tick.ask)
        bar_open = bucket[0].bid
        bar_high = max(prices)
        bar_low = min(prices)
        bar_close = bucket[-1].ask
        volume = len(bucket)  # tick count as proxy volume; caller can override
        bars.append(
            Bar(
                symbol_id=sym_id,
                symbol_name=symbol_name,
                period=period,
                open=bar_open,
                high=bar_high,
                low=bar_low,
                close=bar_close,
                volume=float(volume),
                timestamp_ms=ts,
                account_id=acc_id,
            )
        )
    return bars


def aggregate_bars_to_bars(
    bars: list[Bar],
    target_period: str,
) -> list[Bar]:
    """Roll lower-timeframe bars up to a higher timeframe.

    Useful for building H1 bars from stored M1 bars without re-reading ticks.
    """
    if not bars:
        return []

    period_seconds = period_to_seconds(target_period)
    groups: dict[int, list[Bar]] = defaultdict(list)
    for bar in bars:
        groups[_bar_start(bar.timestamp_ms, period_seconds)].append(bar)

    result: list[Bar] = []
    first = bars[0]
    for ts in sorted(groups):
        bucket = groups[ts]
        result.append(
            Bar(
                symbol_id=first.symbol_id,
                symbol_name=first.symbol_name or str(first.symbol_id),
                period=target_period,
                open=bucket[0].open,
                high=max(b.high for b in bucket),
                low=min(b.low for b in bucket),
                close=bucket[-1].close,
                volume=sum(b.volume for b in bucket),
                timestamp_ms=ts,
                account_id=first.account_id,
            )
        )
    return result
