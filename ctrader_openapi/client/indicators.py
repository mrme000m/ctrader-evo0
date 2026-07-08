"""Pure-function technical indicators and composable signal conditions.

Indicators operate on :class:`~ctrader_openapi.client.series.OHLCVSeries`.
Conditions can be combined with ``&``, ``|`` and ``~`` to build complex rules
that are evaluated every time new market data arrives.

Requires ``numpy``.  Install with ``pip install ctrader-openapi[indicators]``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

from ctrader_openapi.client.series import OHLCVSeries


def _ensure_numpy() -> None:
    if np is None:
        raise RuntimeError(
            "numpy is required for indicators. "
            "Install with: pip install ctrader-openapi[indicators]"
        )


class Indicator(ABC):
    """Abstract indicator that computes a scalar from a price series."""

    def __init__(self, period: int):
        _ensure_numpy()
        self.period = period

    @abstractmethod
    def compute(self, series: OHLCVSeries) -> float | None:
        """Return the current indicator value, or None if data is insufficient."""


class SMA(Indicator):
    """Simple Moving Average."""

    def compute(self, series: OHLCVSeries) -> float | None:
        if series.count < self.period:
            return None
        return float(np.mean(series.get_close(self.period)))


class EMA(Indicator):
    """Exponential Moving Average."""

    def compute(self, series: OHLCVSeries) -> float | None:
        if series.count < self.period:
            return None
        closes = series.get_close(self.period)
        k = 2.0 / (self.period + 1)
        ema = closes[0]
        for c in closes[1:]:
            ema = c * k + ema * (1 - k)
        return float(ema)


class RSI(Indicator):
    """Relative Strength Index (14-period by convention)."""

    def compute(self, series: OHLCVSeries) -> float | None:
        n = self.period + 1
        if series.count < n:
            return None
        closes = series.get_close(n)
        deltas = np.diff(closes)
        gains = np.where(deltas > 0, deltas, 0.0)
        losses = np.where(deltas < 0, -deltas, 0.0)
        avg_gain = np.mean(gains[-self.period :])
        avg_loss = np.mean(losses[-self.period :])
        if avg_loss == 0:
            return 100.0
        return float(100.0 - 100.0 / (1.0 + avg_gain / avg_loss))


class ATR(Indicator):
    """Average True Range."""

    def compute(self, series: OHLCVSeries) -> float | None:
        if series.count < self.period + 1:
            return None
        c = series.close[: series.count]
        h = series.high[: series.count]
        lo = series.low[: series.count]
        tr = np.maximum(
            h[-self.period :] - lo[-self.period :],
            np.maximum(
                np.abs(h[-self.period :] - c[-self.period - 1 : -1]),
                np.abs(lo[-self.period :] - c[-self.period - 1 : -1]),
            ),
        )
        return float(np.mean(tr))


class Momentum(Indicator):
    """Price momentum: (close - close[N]) / close[N] * 100."""

    def compute(self, series: OHLCVSeries) -> float | None:
        n = self.period + 1
        if series.count < n:
            return None
        closes = series.get_close(n)
        ref = closes[-n]
        if ref == 0:
            return None
        return float((closes[-1] - ref) / ref * 100.0)


class ROC(Indicator):
    """Rate of Change: (close / close[N] - 1) * 100."""

    def compute(self, series: OHLCVSeries) -> float | None:
        n = self.period + 1
        if series.count < n:
            return None
        closes = series.get_close(n)
        ref = closes[-n]
        if ref == 0:
            return None
        return float((closes[-1] / ref - 1.0) * 100.0)


class Stochastic(Indicator):
    """Stochastic Oscillator %K (slow %D can be derived via SMA of %K)."""

    def compute(self, series: OHLCVSeries) -> float | None:
        if series.count < self.period:
            return None
        o, h, lo, c = series.get_ohlc(self.period)
        lowest = np.min(lo)
        highest = np.max(h)
        if highest == lowest:
            return 50.0
        return float((c[-1] - lowest) / (highest - lowest) * 100.0)


class MACD:
    """MACD returns (macd_line, signal_line, histogram).

    Not a pure :class:`Indicator` because it returns a tuple.
    """

    def __init__(self, fast: int = 12, slow: int = 26, signal: int = 9):
        self.fast = fast
        self.slow = slow
        self.signal = signal

    def compute(self, series: OHLCVSeries) -> tuple[float, float, float] | None:
        if series.count < self.slow + self.signal:
            return None
        closes = series.get_close(series.count)
        fast_ema = self._ema(closes, self.fast)
        slow_ema = self._ema(closes, self.slow)
        macd_line = fast_ema - slow_ema
        # Signal is EMA of MACD line — approximate from available history
        macd_series = []
        k_fast = 2.0 / (self.fast + 1)
        k_slow = 2.0 / (self.slow + 1)
        fe = closes[0]
        se = closes[0]
        for price in closes[1:]:
            fe = price * k_fast + fe * (1 - k_fast)
            se = price * k_slow + se * (1 - k_slow)
            macd_series.append(fe - se)
        signal_ema = self._ema(np.array(macd_series), self.signal)
        histogram = macd_line - signal_ema
        return float(macd_line), float(signal_ema), float(histogram)

    @staticmethod
    def _ema(values: np.ndarray, period: int) -> float:
        k = 2.0 / (period + 1)
        ema = values[0]
        for v in values[1:]:
            ema = v * k + ema * (1 - k)
        return float(ema)


# ── Condition algebra ─────────────────────────────────────────────────────────


class Condition(ABC):
    """Boolean condition evaluated against a price series."""

    @abstractmethod
    def evaluate(self, series: OHLCVSeries) -> bool: ...

    def __and__(self, other: Condition) -> AndCondition:
        return AndCondition(self, other)

    def __or__(self, other: Condition) -> OrCondition:
        return OrCondition(self, other)

    def __invert__(self) -> NotCondition:
        return NotCondition(self)


class IndicatorCondition(Condition):
    """Compare an indicator value to a threshold.

    Supported operators: ``>``, ``<``, ``>=``, ``<=``, ``==``, ``cross_above``,
    ``cross_below``.
    """

    def __init__(
        self,
        indicator: Indicator,
        op: str,
        threshold: float,
        name: str | None = None,
    ):
        self._indicator = indicator
        self._op = op
        self._threshold = threshold
        self._last_value: float | None = None
        self._name = name or f"{indicator.__class__.__name__}{op}{threshold}"

    def evaluate(self, series: OHLCVSeries) -> bool:
        val = self._indicator.compute(series)
        if val is None:
            return False
        result = self._compare(val, self._last_value)
        self._last_value = val
        return result

    def _compare(self, val: float, last: float | None) -> bool:
        if self._op == ">":
            return val > self._threshold
        if self._op == "<":
            return val < self._threshold
        if self._op == ">=":
            return val >= self._threshold
        if self._op == "<=":
            return val <= self._threshold
        if self._op == "==":
            return abs(val - self._threshold) < 1e-9
        if self._op == "cross_above":
            return last is not None and last <= self._threshold < val
        if self._op == "cross_below":
            return last is not None and last >= self._threshold > val
        return False

    @property
    def name(self) -> str:
        return self._name


class CrossCondition(Condition):
    """True when a fast indicator crosses above or below a slow indicator."""

    def __init__(
        self,
        fast: Indicator,
        slow: Indicator,
        direction: str = "above",
        name: str | None = None,
    ):
        self._fast = fast
        self._slow = slow
        self._direction = direction
        self._prev_diff: float | None = None
        self._name = name or f"Cross({fast.__class__.__name__}/{slow.__class__.__name__},{direction})"

    def evaluate(self, series: OHLCVSeries) -> bool:
        f = self._fast.compute(series)
        s = self._slow.compute(series)
        if f is None or s is None:
            return False
        diff = f - s
        result = False
        if self._prev_diff is not None:
            if self._direction == "above":
                result = self._prev_diff <= 0 < diff
            else:
                result = self._prev_diff >= 0 > diff
        self._prev_diff = diff
        return result

    @property
    def name(self) -> str:
        return self._name


class AndCondition(Condition):
    def __init__(self, *conditions: Condition):
        self._conditions = conditions

    def evaluate(self, series: OHLCVSeries) -> bool:
        return all(c.evaluate(series) for c in self._conditions)

    @property
    def name(self) -> str:
        return " AND ".join(c.name for c in self._conditions if hasattr(c, "name"))


class OrCondition(Condition):
    def __init__(self, *conditions: Condition):
        self._conditions = conditions

    def evaluate(self, series: OHLCVSeries) -> bool:
        return any(c.evaluate(series) for c in self._conditions)

    @property
    def name(self) -> str:
        return " OR ".join(c.name for c in self._conditions if hasattr(c, "name"))


class NotCondition(Condition):
    def __init__(self, condition: Condition):
        self._condition = condition

    def evaluate(self, series: OHLCVSeries) -> bool:
        return not self._condition.evaluate(series)

    @property
    def name(self) -> str:
        inner = self._condition.name if hasattr(self._condition, "name") else "?"
        return f"NOT({inner})"


class MTFCondition(Condition):
    """Require the same condition to be true on two timeframes simultaneously."""

    def __init__(
        self,
        condition: Condition,
        series_registry: Any,  # SeriesRegistry
        symbol_id: int,
        tf1: str,
        tf2: str,
        name: str | None = None,
    ):
        self._cond = condition
        self._registry = series_registry
        self._symbol_id = symbol_id
        self._tf1 = tf1
        self._tf2 = tf2
        self._name = name or f"MTF({condition.name},{tf1}/{tf2})"

    def evaluate(self, _: OHLCVSeries) -> bool:
        s1 = self._registry.get(self._symbol_id, self._tf1)
        s2 = self._registry.get(self._symbol_id, self._tf2)
        if s1.count == 0 or s2.count == 0:
            return False
        return self._cond.evaluate(s1) and self._cond.evaluate(s2)

    @property
    def name(self) -> str:
        return self._name
