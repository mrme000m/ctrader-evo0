"""Health check and Prometheus metrics endpoints."""

from __future__ import annotations

import time

from aiohttp import web

from ctrader_openapi.client.connection import MultiAccountSessionManager

_START_TIME = time.time()


async def health(request: web.Request) -> web.Response:
    """Health check endpoint for monitoring and load balancer probes."""
    manager: MultiAccountSessionManager = request.app["manager"]
    demo = manager.demo
    live = manager.live

    demo_states = demo.account_state.all_states
    live_states = live.account_state.all_states

    return web.json_response(
        {
            "status": "healthy",
            "uptime_seconds": round(time.time() - _START_TIME, 1),
            "connections": {
                "demo": {
                    "connected": demo.is_connected,
                    "accounts_authorized": len(demo.accounts),
                    "open_positions": sum(
                        s.position_count for s in demo_states.values()
                    ),
                    "pending_orders": sum(
                        s.order_count for s in demo_states.values()
                    ),
                },
                "live": {
                    "connected": live.is_connected,
                    "accounts_authorized": len(live.accounts),
                    "open_positions": sum(
                        s.position_count for s in live_states.values()
                    ),
                    "pending_orders": sum(
                        s.order_count for s in live_states.values()
                    ),
                },
            },
            "risk": {
                "demo_halted": getattr(demo.risk_manager, "is_halted", False),
                "live_halted": getattr(live.risk_manager, "is_halted", False),
            },
        }
    )


async def metrics(request: web.Request) -> web.Response:
    """Prometheus-compatible /metrics endpoint."""
    manager: MultiAccountSessionManager = request.app["manager"]
    demo = manager.demo
    live = manager.live

    demo_states = demo.account_state.all_states
    live_states = live.account_state.all_states
    uptime = time.time() - _START_TIME

    cm = getattr(demo, "metrics", None)
    lines: list[str] = [
        "# HELP ctrader_uptime_seconds Server uptime",
        "# TYPE ctrader_uptime_seconds gauge",
        f"ctrader_uptime_seconds {uptime:.1f}",
        "",
        "# HELP ctrader_connected Whether the environment connection is up",
        "# TYPE ctrader_connected gauge",
        f'ctrader_connected{{env="demo"}} {1 if demo.is_connected else 0}',
        f'ctrader_connected{{env="live"}} {1 if live.is_connected else 0}',
        "",
        "# HELP ctrader_accounts_authorized Number of authorized accounts",
        "# TYPE ctrader_accounts_authorized gauge",
        f'ctrader_accounts_authorized{{env="demo"}} {len(demo.accounts)}',
        f'ctrader_accounts_authorized{{env="live"}} {len(live.accounts)}',
        "",
        "# HELP ctrader_open_positions Total open positions",
        "# TYPE ctrader_open_positions gauge",
        f'ctrader_open_positions{{env="demo"}} '
        f'{sum(s.position_count for s in demo_states.values())}',
        f'ctrader_open_positions{{env="live"}} '
        f'{sum(s.position_count for s in live_states.values())}',
        "",
        "# HELP ctrader_pending_orders Total pending orders",
        "# TYPE ctrader_pending_orders gauge",
        f'ctrader_pending_orders{{env="demo"}} '
        f'{sum(s.order_count for s in demo_states.values())}',
        f'ctrader_pending_orders{{env="live"}} '
        f'{sum(s.order_count for s in live_states.values())}',
    ]

    if cm is not None:
        summary = cm.summary()
        ctr = summary.get("counters", {})
        lines.extend([
            "",
            "# HELP ctrader_requests_total Total requests sent",
            "# TYPE ctrader_requests_total counter",
            f"ctrader_requests_total {ctr.get('requests_total', 0)}",
            "",
            "# HELP ctrader_request_errors_total Total request errors",
            "# TYPE ctrader_request_errors_total counter",
            f"ctrader_request_errors_total {ctr.get('request_errors_total', 0)}",
            "",
            "# HELP ctrader_reconnects_total Total reconnects",
            "# TYPE ctrader_reconnects_total counter",
            f"ctrader_reconnects_total {ctr.get('reconnects_total', 0)}",
            "",
            "# HELP ctrader_messages_received_total Total messages received",
            "# TYPE ctrader_messages_received_total counter",
            f"ctrader_messages_received_total {ctr.get('messages_received_total', 0)}",
            "",
            "# HELP ctrader_messages_sent_total Total messages sent",
            "# TYPE ctrader_messages_sent_total counter",
            f"ctrader_messages_sent_total {ctr.get('messages_sent_total', 0)}",
            "",
            "# HELP ctrader_orders_submitted_total Total orders submitted",
            "# TYPE ctrader_orders_submitted_total counter",
            f"ctrader_orders_submitted_total {ctr.get('orders_submitted_total', 0)}",
            "",
            "# HELP ctrader_order_errors_total Total order errors",
            "# TYPE ctrader_order_errors_total counter",
            f"ctrader_order_errors_total {ctr.get('order_errors_total', 0)}",
            "",
            "# HELP ctrader_ticks_received_total Total ticks received",
            "# TYPE ctrader_ticks_received_total counter",
            f"ctrader_ticks_received_total {ctr.get('ticks_received_total', 0)}",
            "",
            "# HELP ctrader_bars_received_total Total bars received",
            "# TYPE ctrader_bars_received_total counter",
            f"ctrader_bars_received_total {ctr.get('bars_received_total', 0)}",
            "",
            "# HELP ctrader_execution_events_total Total execution events",
            "# TYPE ctrader_execution_events_total counter",
            f"ctrader_execution_events_total {ctr.get('execution_events_total', 0)}",
            "",
            "# HELP ctrader_dead_lettered_total Total dead-lettered events",
            "# TYPE ctrader_dead_lettered_total counter",
            f"ctrader_dead_lettered_total {ctr.get('dead_lettered_total', 0)}",
        ])

    return web.Response(
        text="\n".join(lines) + "\n",
        content_type="text/plain; version=0.0.4",
    )
