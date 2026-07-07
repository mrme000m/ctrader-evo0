"""Test client components: hub, metrics, connection helpers."""

from __future__ import annotations

import time

from ctrader_openapi import CTraderHub
from ctrader_openapi.client.metrics import ClientMetrics
from ctrader_openapi.common.utils import calculate_position_size


class TestHub:
    def test_connected_false_when_not_connected(self):
        hub = CTraderHub(client_id="t", client_secret="s")
        assert hub.connected is False

    def test_remove_account_has_method(self):
        hub = CTraderHub(client_id="t", client_secret="s")
        assert hasattr(hub, "remove_account")

    def test_event_bus_accessible(self):
        hub = CTraderHub(client_id="t", client_secret="s")
        assert hub.event_bus is not None

    def test_demo_live_accessible(self):
        hub = CTraderHub(client_id="t", client_secret="s")
        assert hub.demo is not None
        assert hub.live is not None

    def test_hub_properties_after_add_account(self):
        hub = CTraderHub(client_id="t", client_secret="s")
        hub.live.is_connected
        assert hub.connected is False


class TestClientMetrics:
    def test_defaults(self):
        cm = ClientMetrics()
        assert cm.requests_total == 0
        assert cm.connected is False

    def test_observe_request(self):
        cm = ClientMetrics()
        cm.observe_request("get_symbols", 150.0)
        assert cm.requests_total == 1
        assert "get_symbols" in cm.latency_ms
        assert cm.latency_ms["get_symbols"] == [150.0]

    def test_observe_error(self):
        cm = ClientMetrics()
        cm.observe_error()
        assert cm.request_errors_total == 1

    def test_observe_reconnect(self):
        cm = ClientMetrics()
        cm.observe_reconnect()
        assert cm.reconnects_total == 1

    def test_observe_message_received(self):
        cm = ClientMetrics()
        cm.observe_message_received(account_id=42)
        assert cm.messages_received_total == 1
        assert cm.account_messages[42] == 1

    def test_observe_message_sent(self):
        cm = ClientMetrics()
        cm.observe_message_sent()
        assert cm.messages_sent_total == 1

    def test_observe_order_submitted(self):
        cm = ClientMetrics()
        cm.observe_order_submitted()
        assert cm.orders_submitted_total == 1

    def test_observe_order_error(self):
        cm = ClientMetrics()
        cm.observe_order_error()
        assert cm.order_errors_total == 1

    def test_observe_tick(self):
        cm = ClientMetrics()
        cm.observe_tick()
        assert cm.ticks_received_total == 1

    def test_observe_bar(self):
        cm = ClientMetrics()
        cm.observe_bar()
        assert cm.bars_received_total == 1

    def test_observe_execution_event(self):
        cm = ClientMetrics()
        cm.observe_execution_event()
        assert cm.execution_events_total == 1

    def test_observe_dead_letter(self):
        cm = ClientMetrics()
        cm.observe_dead_letter()
        assert cm.dead_lettered_total == 1

    def test_set_gauges(self):
        cm = ClientMetrics()
        cm.set_connected(True)
        cm.set_accounts_authorized(3)
        cm.set_open_positions(5)
        cm.set_pending_orders(2)
        cm.set_tick_queue_size(100)
        cm.set_pending_futures(4)
        assert cm.connected is True
        assert cm.accounts_authorized == 3
        assert cm.open_positions == 5
        assert cm.pending_orders == 2
        assert cm.tick_queue_size == 100
        assert cm.pending_futures == 4

    def test_summary(self):
        cm = ClientMetrics()
        cm.observe_request("get_symbols", 100.0)
        cm.observe_order_submitted()
        summary = cm.summary()
        assert "uptime_seconds" in summary
        assert "counters" in summary
        assert "gauges" in summary
        assert "latency" in summary
        counters = summary["counters"]
        assert counters["requests_total"] == 1
        assert counters["orders_submitted_total"] == 1

    def test_percentile(self):
        cm = ClientMetrics()
        for i in range(10):
            cm.observe_request("test", float(i * 10))
        p50 = cm.percentile("test", 50)
        p95 = cm.percentile("test", 95)
        assert p50 is not None
        assert p95 is not None

    def test_percentile_empty(self):
        cm = ClientMetrics()
        assert cm.percentile("nonexistent", 50) is None

    def test_latency_bounded(self):
        cm = ClientMetrics()
        for i in range(2000):
            cm.observe_request("flood", float(i))
        assert len(cm.latency_ms["flood"]) == 1000


class TestPositionSizingEdgeCases:
    def test_negative_pips(self):
        lots = calculate_position_size(10000, 0.01, -10, min_lots=0.01)
        assert lots == 0.01

    def test_zero_equity(self):
        lots = calculate_position_size(0, 0.01, 20, min_lots=0.01)
        assert lots == 0.01

    def test_large_values(self):
        lots = calculate_position_size(100000, 0.05, 50)
        assert lots > 0
        assert lots <= 100
