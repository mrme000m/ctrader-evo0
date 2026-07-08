"""
SetupMonitor — continuous market-scan engine for the cTrader Open API server.

Watches symbols across multiple timeframes, evaluates indicator conditions,
and fires pluggable actions (webhooks, callbacks, event-bus broadcasts) when
setups trigger.  Designed to run as an aiohttp background task or standalone.

Example setup definition::

    monitor.register(SetupConfig(
        name="XAUUSD_M1_BULL_PULLBACK",
        symbol_id=41,
        account_id=45096504,
        is_live=False,
        conditions=[
            SetupCondition(indicator="EMA", params={"period": 9}, op="<", threshold=0,
                           rel="price_vs_ema", timeframe="M1"),
            SetupCondition(indicator="RSI", params={"period": 14}, op="<", threshold=35,
                           timeframe="M1"),
        ],
        actions=[
            WebhookAction(url="https://hooks.example.com/trades", headers={"X-Key": "abc"}),
            BusAction(event_type="SETUP"),
        ],
        cooldown_seconds=300,
        scan_interval=5.0,
    ))

The monitor evaluates every ``scan_interval`` seconds.  When **all** conditions
are met and the cooldown has elapsed, every action in the list is executed
concurrently.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

import aiohttp

from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.client.indicators import (
    ATR,
    EMA,
    MACD,
    RSI,
    SMA,
    Momentum,
    Stochastic,
)
from ctrader_openapi.client.series import OHLCVSeries
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.store import MarketDataStore

logger = logging.getLogger(__name__)

_INDICATOR_MAP: dict[str, type] = {
    "SMA": SMA,
    "EMA": EMA,
    "RSI": RSI,
    "ATR": ATR,
    "Momentum": Momentum,
    "Stochastic": Stochastic,
    "MACD": MACD,
}


# ── Data model ──────────────────────────────────────────────────────────────


class SetupCondition:
    """A single indicator condition evaluated over a timeframe.

    Parameters
    ----------
    indicator:
        One of ``SMA``, ``EMA``, ``RSI``, ``ATR``, ``Momentum``,
        ``Stochastic``, ``MACD``.
    params:
        Constructor kwargs for the indicator (e.g. ``{"period": 14}``).
    op:
        Comparison operator: ``>``, ``<``, ``>=``, ``<=``, ``==``,
        ``cross_above``, ``cross_below``.
    threshold:
        Static threshold to compare the indicator value against.
    rel:
        If ``"price_vs_ema"`` (or similar), compare ``close[-1]`` against
        the indicator value instead of ``threshold``.  Otherwise pass
        ``None`` to use ``threshold`` directly.
    timeframe:
        Bar period to load (``M1``, ``M5``, ``H1``, …).
    """

    def __init__(
        self,
        indicator: str,
        params: dict[str, Any] | None = None,
        op: str = ">",
        threshold: float = 0.0,
        rel: str | None = None,
        timeframe: str = "M1",
    ) -> None:
        self.indicator = indicator
        self.params = params or {}
        self.op = op
        self.threshold = threshold
        self.rel = rel
        self.timeframe = timeframe
        self._last_value: float | None = None
        self._indicator_cls = _INDICATOR_MAP.get(self.indicator)
        if self._indicator_cls is None:
            raise ValueError(f"Unknown indicator: {self.indicator}")

    def describe(self) -> str:
        if self.rel:
            return (
                f"price {self.op} {self.indicator}"
                f"({self.params}) on {self.timeframe}"
            )
        return (
            f"{self.indicator}({self.params}) {self.op} {self.threshold}"
            f" on {self.timeframe}"
        )

    def evaluate(self, series: OHLCVSeries) -> bool:
        indic = self._indicator_cls(**self.params)
        val = indic.compute(series)
        if val is None:
            return False
        # MACD returns a tuple
        if isinstance(val, tuple):
            val = val[0]
        # Relative comparison (price vs indicator)
        if self.rel:
            cmp_val = series.last_close
            if cmp_val is None:
                return False
        else:
            cmp_val = self.threshold
        result = self._compare(float(val), float(cmp_val), self._last_value)
        self._last_value = float(val)
        return result

    def _compare(self, indicator_val: float, cmp_val: float, last_val: float | None) -> bool:
        op = self.op
        if op == ">":
            return indicator_val > cmp_val
        if op == "<":
            return indicator_val < cmp_val
        if op == ">=":
            return indicator_val >= cmp_val
        if op == "<=":
            return indicator_val <= cmp_val
        if op == "==":
            return abs(indicator_val - cmp_val) < 1e-9
        if op == "cross_above":
            return last_val is not None and last_val <= cmp_val < indicator_val
        if op == "cross_below":
            return last_val is not None and last_val >= cmp_val > indicator_val
        return False


@dataclass(slots=True)
class SetupConfig:
    """Full definition of a market-setup watch."""

    name: str
    symbol_id: int
    account_id: int
    is_live: bool = False
    conditions: list[SetupCondition] = field(default_factory=list)
    actions: list[SetupAction] = field(default_factory=list)
    cooldown_seconds: float = 300.0
    scan_interval: float = 5.0
    enabled: bool = True
    min_bars_required: int = 30


@dataclass(slots=True)
class SetupFiredEvent:
    """Payload published when a setup triggers."""

    setup_name: str
    symbol_id: int
    symbol_name: str
    account_id: int
    is_live: bool
    timestamp: float
    details: dict[str, Any] = field(default_factory=dict)
    bar_count: int = 0


# ── Actions ─────────────────────────────────────────────────────────────────


@dataclass
class SetupSignalEvent:
    """Published on the event bus when a setup fires."""
    name: str
    payload: SetupFiredEvent
    timestamp: float


class SetupAction(ABC):
    """Pluggable action executed when a setup fires."""

    @abstractmethod
    async def execute(self, event: SetupFiredEvent) -> None:
        ...


class WebhookAction(SetupAction):
    """POST the fired event as JSON to a remote URL."""

    def __init__(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        timeout: float = 10.0,
    ) -> None:
        self.url = url
        self.headers = headers or {}
        self.timeout = timeout

    async def execute(self, event: SetupFiredEvent) -> None:
        payload = {
            "setup": event.setup_name,
            "symbol_id": event.symbol_id,
            "symbol_name": event.symbol_name,
            "account_id": event.account_id,
            "environment": "live" if event.is_live else "demo",
            "timestamp": event.timestamp,
            "details": event.details,
            "bar_count": event.bar_count,
        }
        try:
            async with aiohttp.ClientSession(
                headers=self.headers, timeout=aiohttp.ClientTimeout(total=self.timeout)
            ) as session:
                async with session.post(self.url, json=payload) as resp:
                    logger.info(
                        "Webhook %s → %s (%s)", self.url, resp.status, await resp.text()
                    )
        except Exception:
            logger.exception("Webhook failed for setup %s", event.setup_name)


class CallbackAction(SetupAction):
    """Invoke an arbitrary async callable."""

    def __init__(self, fn: Callable[[SetupFiredEvent], Any]) -> None:
        self._fn = fn

    async def execute(self, event: SetupFiredEvent) -> None:
        try:
            result = self._fn(event)
            if asyncio.iscoroutine(result):
                await result
        except Exception:
            logger.exception("Callback failed for setup %s", event.setup_name)


class BusAction(SetupAction):
    """Publish a ``SetupFiredEvent`` onto the shared ``AsyncEventBus``."""

    def __init__(self, event_type: str = "SETUP", bus: AsyncEventBus | None = None) -> None:
        self.event_type = event_type
        self._bus = bus

    async def execute(self, event: SetupFiredEvent) -> None:
        bus = self._bus
        if bus is None:
            logger.warning("BusAction has no bus reference; skipping")
            return
        try:
            await bus.publish(
                SetupSignalEvent(
                    name=self.event_type,
                    payload=event,
                    timestamp=time.time(),
                )
            )
        except Exception:
            logger.exception("Bus publish failed for setup %s", event.setup_name)


# ── Monitor engine ──────────────────────────────────────────────────────────


class SetupMonitor:
    """Continuous market-scan engine.

    Parameters
    ----------
    store:
        Shared ``MarketDataStore`` (reads bars).
    indicator_service:
        Shared ``IndicatorService`` (optional; monitor builds its own series).
    bus:
        Shared ``AsyncEventBus`` for broadcasting fired events.
    default_scan_interval:
        Default seconds between scans when a setup doesn't specify its own.
    """

    def __init__(
        self,
        store: MarketDataStore,
        indicator_service: IndicatorService | None = None,
        bus: AsyncEventBus | None = None,
        default_scan_interval: float = 5.0,
    ) -> None:
        self.store = store
        self.indicator_service = indicator_service
        self.bus = bus
        self.default_scan_interval = default_scan_interval

        self._setups: dict[str, SetupConfig] = {}
        self._last_fired: dict[str, float] = {}
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._symbol_names: dict[int, str] = {}

    # ── Public API ──────────────────────────────────────────────────────────

    def register(self, setup: SetupConfig) -> None:
        """Add or overwrite a setup watch."""
        self._setups[setup.name] = setup
        logger.info("Registered setup: %s", setup.name)

    def unregister(self, name: str) -> SetupConfig | None:
        """Remove a setup watch."""
        return self._setups.pop(name, None)

    def get(self, name: str) -> SetupConfig | None:
        return self._setups.get(name)

    def list_setups(self) -> list[SetupConfig]:
        return list(self._setups.values())

    def summary(self) -> list[dict[str, Any]]:
        """JSON-serialisable status for dashboards."""
        now = time.time()
        return [
            {
                "name": s.name,
                "symbol_id": s.symbol_id,
                "enabled": s.enabled,
                "conditions": [c.describe() for c in s.conditions],
                "cooldown_seconds": s.cooldown_seconds,
                "scan_interval": s.scan_interval,
                "last_fired": self._last_fired.get(s.name),
                "seconds_since_last_fire": (
                    now - self._last_fired[s.name]
                    if s.name in self._last_fired
                    else None
                ),
            }
            for s in self._setups.values()
        ]

    async def start(self) -> None:
        """Launch the periodic scan loop."""
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._scan_loop())
        logger.info("SetupMonitor started (%d setups)", len(self._setups))

    async def stop(self) -> None:
        """Stop the scan loop."""
        if not self._running:
            return
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        logger.info("SetupMonitor stopped")

    def set_symbol_name(self, symbol_id: int, name: str) -> None:
        self._symbol_names[symbol_id] = name

    # ── Core loop ───────────────────────────────────────────────────────────

    async def _scan_loop(self) -> None:
        while self._running:
            t0 = time.time()
            try:
                for setup in list(self._setups.values()):
                    if not setup.enabled:
                        continue
                    await self._evaluate_setup(setup)
            except Exception:
                logger.exception("Scan loop iteration failed")
            # Dynamic sleep: respect the shortest scan_interval
            sleep_for = min(
                (s.scan_interval or self.default_scan_interval for s in self._setups.values()),
                default=self.default_scan_interval,
            )
            elapsed = time.time() - t0
            await asyncio.sleep(max(sleep_for - elapsed, 0.1))

    async def _evaluate_setup(self, setup: SetupConfig) -> None:
        # Cooldown guard
        now = time.time()
        last = self._last_fired.get(setup.name, 0)
        if now - last < setup.cooldown_seconds:
            return

        # Group conditions by timeframe (one bar load per TF)
        by_tf: dict[str, list[SetupCondition]] = {}
        for c in setup.conditions:
            by_tf.setdefault(c.timeframe, []).append(c)

        all_met = True
        details: dict[str, Any] = {}
        total_bars = 0

        for tf, conds in by_tf.items():
            bars = await self.store.get_bars(
                setup.symbol_id, tf, from_timestamp_ms=0, to_timestamp_ms=int(now * 1000), limit=1000
            )
            if len(bars) < setup.min_bars_required:
                all_met = False
                details[tf] = {"error": f"{len(bars)} bars < {setup.min_bars_required} required"}
                break

            total_bars = max(total_bars, len(bars))
            series = OHLCVSeries(capacity=len(bars))
            for b in bars:
                series.push(b.open, b.high, b.low, b.close, b.volume, b.timestamp_ms)

            for cond in conds:
                result = cond.evaluate(series)
                details[f"{tf}_{cond.indicator}"] = {
                    "met": result,
                    "last_value": cond._last_value,
                }
                if not result:
                    all_met = False

            if not all_met:
                break

        if all_met:
            self._last_fired[setup.name] = now
            event = SetupFiredEvent(
                setup_name=setup.name,
                symbol_id=setup.symbol_id,
                symbol_name=self._symbol_names.get(setup.symbol_id, str(setup.symbol_id)),
                account_id=setup.account_id,
                is_live=setup.is_live,
                timestamp=now,
                details=details,
                bar_count=total_bars,
            )
            logger.warning("🚨 SETUP FIRED: %s", setup.name)
            await self._fire_actions(setup, event)

    async def _fire_actions(self, setup: SetupConfig, event: SetupFiredEvent) -> None:
        if not setup.actions:
            logger.info("Setup %s fired but has no actions", setup.name)
            return
        await asyncio.gather(
            *[a.execute(event) for a in setup.actions],
            return_exceptions=True,
        )
