"""Lightweight in-memory metrics collection with zero external dependencies.

The :class:`ClientMetrics` class tracks operational counters, gauges, and
latency histograms.  It is designed for exposure via a REST ``/metrics``
endpoint or structured logging — not for a full Prometheus/Grafana pipeline.

All collections are bounded to prevent memory growth during long-running
sessions.  Latency samples are capped at 1000 per label and percentiles
are computed on demand.
"""

from __future__ import annotations

import logging
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

_MAX_SAMPLES = 1000


@dataclass
class ClientMetrics:
    """In-memory operational metrics for the cTrader client framework."""

    # ── Counters ──────────────────────────────────────────────────────────────

    requests_total: int = 0
    request_errors_total: int = 0
    reconnects_total: int = 0
    messages_received_total: int = 0
    messages_sent_total: int = 0
    orders_submitted_total: int = 0
    order_errors_total: int = 0
    ticks_received_total: int = 0
    bars_received_total: int = 0
    execution_events_total: int = 0
    dead_lettered_total: int = 0

    # ── Gauges ────────────────────────────────────────────────────────────────

    connected: bool = False
    accounts_authorized: int = 0
    open_positions: int = 0
    pending_orders: int = 0
    tick_queue_size: int = 0
    pending_futures: int = 0

    # ── Latency histograms (label → samples) ──────────────────────────────────

    latency_ms: dict[str, list[float]] = field(
        default_factory=lambda: defaultdict(list)
    )

    # ── Per-account counters ──────────────────────────────────────────────────

    account_messages: dict[int, int] = field(default_factory=lambda: defaultdict(int))

    # ── Timing ────────────────────────────────────────────────────────────────

    _start_time: float = field(default_factory=time.time)

    # ── Recording methods ─────────────────────────────────────────────────────

    def observe_request(self, name: str, duration_ms: float) -> None:
        """Record a request with its latency."""
        self.requests_total += 1
        samples = self.latency_ms[name]
        samples.append(duration_ms)
        if len(samples) > _MAX_SAMPLES:
            del samples[: len(samples) - _MAX_SAMPLES]

    def observe_error(self) -> None:
        self.request_errors_total += 1

    def observe_reconnect(self) -> None:
        self.reconnects_total += 1

    def observe_message_received(self, account_id: int | None = None) -> None:
        self.messages_received_total += 1
        if account_id is not None:
            self.account_messages[account_id] += 1

    def observe_message_sent(self) -> None:
        self.messages_sent_total += 1

    def observe_order_submitted(self) -> None:
        self.orders_submitted_total += 1

    def observe_order_error(self) -> None:
        self.order_errors_total += 1

    def observe_tick(self) -> None:
        self.ticks_received_total += 1

    def observe_bar(self) -> None:
        self.bars_received_total += 1

    def observe_execution_event(self) -> None:
        self.execution_events_total += 1

    def observe_dead_letter(self) -> None:
        self.dead_lettered_total += 1

    def set_connected(self, connected: bool) -> None:
        self.connected = connected

    def set_accounts_authorized(self, count: int) -> None:
        self.accounts_authorized = count

    def set_open_positions(self, count: int) -> None:
        self.open_positions = count

    def set_pending_orders(self, count: int) -> None:
        self.pending_orders = count

    def set_tick_queue_size(self, size: int) -> None:
        self.tick_queue_size = size

    def set_pending_futures(self, count: int) -> None:
        self.pending_futures = count

    # ── Summary / export ──────────────────────────────────────────────────────

    def percentile(self, label: str, p: float) -> float | None:
        """Return the p-th percentile (0-100) for a latency label."""
        samples = self.latency_ms.get(label)
        if not samples:
            return None
        sorted_samples = sorted(samples)
        idx = int(len(sorted_samples) * p / 100.0)
        idx = min(idx, len(sorted_samples) - 1)
        return sorted_samples[idx]

    def summary(self) -> dict[str, Any]:
        """Return a JSON-serialisable summary of all metrics."""
        latency_summary: dict[str, Any] = {}
        for label, samples in self.latency_ms.items():
            if not samples:
                continue
            sorted_samples = sorted(samples)
            n = len(sorted_samples)
            latency_summary[label] = {
                "count": n,
                "min_ms": sorted_samples[0],
                "max_ms": sorted_samples[-1],
                "p50_ms": sorted_samples[min(n // 2, n - 1)],
                "p95_ms": sorted_samples[min(int(n * 0.95), n - 1)],
                "p99_ms": sorted_samples[min(int(n * 0.99), n - 1)],
            }

        return {
            "uptime_seconds": round(time.time() - self._start_time, 1),
            "counters": {
                "requests_total": self.requests_total,
                "request_errors_total": self.request_errors_total,
                "reconnects_total": self.reconnects_total,
                "messages_received_total": self.messages_received_total,
                "messages_sent_total": self.messages_sent_total,
                "orders_submitted_total": self.orders_submitted_total,
                "order_errors_total": self.order_errors_total,
                "ticks_received_total": self.ticks_received_total,
                "bars_received_total": self.bars_received_total,
                "execution_events_total": self.execution_events_total,
                "dead_lettered_total": self.dead_lettered_total,
            },
            "gauges": {
                "connected": self.connected,
                "accounts_authorized": self.accounts_authorized,
                "open_positions": self.open_positions,
                "pending_orders": self.pending_orders,
                "tick_queue_size": self.tick_queue_size,
                "pending_futures": self.pending_futures,
            },
            "latency": latency_summary,
            "per_account": dict(self.account_messages),
        }
