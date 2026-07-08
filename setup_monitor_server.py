#!/usr/bin/env python3
"""
Standalone Setup Monitor Server — continuous market scanning + webhook firing.

This script runs independently of ``ctrader-server``. It:
  1. Connects to cTrader demo servers
  2. Loads symbol metadata
  3. Starts a ``SetupMonitor`` background loop
  4. Watches XAUUSD for a bullish pullback (price < EMA9 + RSI < 35)
  5. Fires a webhook + prints to console when the setup triggers
  6. Exposes a tiny aiohttp admin API on port 3400

Usage:
    export CTRADER_CLIENT_ID=...
    export CTRADER_CLIENT_SECRET=...
    python setup_monitor_server.py

Endpoints (admin):
    GET  /health          → monitor status
    GET  /api/setups      → list active setups
    POST /api/setups      → register a new setup (JSON body)
    DEL  /api/setups/{n}  → unregister

Environment variables:
    SYMBOL_ID      default 41  (XAUUSD on Pepperstone demo)
    WEBHOOK_URL    optional webhook destination
    PORT           admin API port (default 3400)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from aiohttp import web

from ctrader_openapi import CTraderHub
from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.store import MarketDataStore
from ctrader_openapi.server.setup_monitor import (
    BusAction,
    CallbackAction,
    SetupConfig,
    SetupCondition,
    SetupFiredEvent,
    SetupMonitor,
    WebhookAction,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)
logger = logging.getLogger("setup_monitor_server")

# ── Config ───────────────────────────────────────────────────────────────────
TOKENS_PATH = Path("/Volumes/ExMac/code/ssfx/frm-evo/ctrader-evo0/tokens.json")
SYMBOL_ID = int(os.environ.get("SYMBOL_ID", "41"))
SYMBOL_NAME = os.environ.get("SYMBOL_NAME", "XAUUSD")
ACCOUNT_ID = int(os.environ.get("ACCOUNT_ID", "0"))
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "")
ADMIN_PORT = int(os.environ.get("PORT", "3400"))
IS_LIVE = os.environ.get("IS_LIVE", "false").lower() == "true"


def _load_token(path: Path = TOKENS_PATH) -> tuple[int, str, bool]:
    data = json.loads(path.read_text())
    accts = data.get("accounts", {})
    if not accts:
        raise RuntimeError("No accounts in tokens.json")
    for aid_str, meta in accts.items():
        if not bool(meta.get("is_live", meta.get("live", False))):
            return int(aid_str), meta["access_token"], False
    first_id, first_meta = next(iter(accts.items()))
    return int(first_id), first_meta["access_token"], bool(first_meta.get("is_live", False))


def _console_action(event: SetupFiredEvent) -> None:
    """Simple stdout action — prints the fired setup in bold."""
    print(
        f"\n{'=' * 60}\n"
        f"  🚨 SETUP FIRED: {event.setup_name}\n"
        f"  Symbol: {event.symbol_name} (id={event.symbol_id})\n"
        f"  Time:   {event.timestamp}\n"
        f"  Details: {json.dumps(event.details, indent=2, default=str)}\n"
        f"{'=' * 60}\n"
    )


# ── Main ─────────────────────────────────────────────────────────────────────

async def main() -> None:
    client_id = os.environ.get("CTRADER_CLIENT_ID", "")
    client_secret = os.environ.get("CTRADER_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        print("ERROR: Set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET")
        raise SystemExit(1)

    account_id, token, is_live_acct = _load_token()
    if ACCOUNT_ID:
        account_id = ACCOUNT_ID

    hub = CTraderHub(client_id=client_id, client_secret=client_secret)
    await hub.add_account(account_id, token, is_live=is_live_acct)
    await hub.connect_all()
    logger.info("Connected → account %d (%s)", account_id, "LIVE" if is_live_acct else "DEMO")

    # Load symbols to resolve names
    conn = hub.get_connection(is_live_acct)
    await conn.market_data.load_symbols(account_id, enrich_limit=300)
    sym_info = conn.market_data.get_symbol(SYMBOL_ID)
    sym_name = sym_info.name if sym_info else SYMBOL_NAME
    logger.info("Symbol resolved: %s (id=%d)", sym_name, SYMBOL_ID)

    # ── Build monitor ───────────────────────────────────────────────────────
    store = MarketDataStore(f"setup_monitor_{int(time.time())}.db")
    monitor = SetupMonitor(
        store=store,
        indicator_service=IndicatorService(store),
        bus=hub.event_bus,
        default_scan_interval=5.0,
    )
    monitor.set_symbol_name(SYMBOL_ID, sym_name)

    # Pre-seed bars from API so the monitor has history immediately
    logger.info("Seeding historical bars (M1/M5/H1) ...")
    now_ms = int(time.time() * 1000)
    for period in ("M1", "M5", "H1"):
        try:
            bars = await hub.get_historical_bars(
                account_id, SYMBOL_ID, period,
                from_timestamp=now_ms - 7 * 24 * 60 * 60 * 1000,
                to_timestamp=now_ms,
                count=200,
                is_live=is_live_acct,
            )
            if bars:
                from ctrader_openapi.common.models import Bar as BarModel
                await store.store_bars([
                    BarModel(
                        symbol_id=b.symbol_id, account_id=account_id, period=period,
                        timestamp_ms=b.timestamp_ms, open=b.open, high=b.high,
                        low=b.low, close=b.close, volume=b.volume, symbol_name=b.symbol_name,
                    )
                    for b in bars
                ])
                logger.info("  %s: stored %d bars", period, len(bars))
        except Exception as exc:
            logger.warning("  %s seed failed: %s", period, exc)
    await store.flush()

    # ── Define default setups ───────────────────────────────────────────────

    # 1. Bullish pullback — price pulls back to EMA9 while RSI is oversold
    actions = [
        CallbackAction(fn=lambda ev: _console_action(ev)),
        BusAction(event_type="SETUP", bus=hub.event_bus),
    ]
    if WEBHOOK_URL:
        actions.append(WebhookAction(url=WEBHOOK_URL))

    monitor.register(SetupConfig(
        name="XAUUSD_M1_BULL_PULLBACK",
        symbol_id=SYMBOL_ID,
        account_id=account_id,
        is_live=is_live_acct,
        conditions=[
            # Price below fast EMA = pullback into support
            SetupCondition(indicator="EMA", params={"period": 9}, op="<", rel="price_vs_ema", timeframe="M1"),
            # RSI oversold (< 35) on M1
            SetupCondition(indicator="RSI", params={"period": 14}, op="<", threshold=35.0, timeframe="M1"),
        ],
        actions=actions,
        cooldown_seconds=60,
        scan_interval=5.0,
    ))

    # 2. Trend continuation — M5 EMA9 > EMA21 + M1 momentum positive
    monitor.register(SetupConfig(
        name="XAUUSD_M5_TREND_CONT",
        symbol_id=SYMBOL_ID,
        account_id=account_id,
        is_live=is_live_acct,
        conditions=[
            SetupCondition(indicator="EMA", params={"period": 9}, op=">", rel="price_vs_ema", timeframe="M5"),
            SetupCondition(indicator="Momentum", params={"period": 14}, op=">", threshold=0.0, timeframe="M1"),
        ],
        actions=[
            CallbackAction(fn=lambda ev: _console_action(ev)),
            BusAction(event_type="SETUP", bus=hub.event_bus),
        ],
        cooldown_seconds=120,
        scan_interval=10.0,
    ))

    # 3. Volatility expansion — ATR spike on M1 relative to H1 baseline
    monitor.register(SetupConfig(
        name="XAUUSD_M1_VOL_SPIKE",
        symbol_id=SYMBOL_ID,
        account_id=account_id,
        is_live=is_live_acct,
        conditions=[
            SetupCondition(indicator="ATR", params={"period": 14}, op=">", threshold=1.5, timeframe="M1"),
        ],
        actions=[
            CallbackAction(fn=lambda ev: _console_action(ev)),
            BusAction(event_type="SETUP", bus=hub.event_bus),
        ],
        cooldown_seconds=300,
        scan_interval=5.0,
    ))

    # ── Subscribe live data so store stays current ──────────────────────────
    md = conn.market_data
    await md.subscribe_spots(account_id, [SYMBOL_ID])
    try:
        await md.subscribe_depth(account_id, [SYMBOL_ID])
    except Exception as exc:
        logger.warning("Depth sub skipped: %s", exc)

    # Auto-persist live ticks into the monitor's store
    async def _auto_persist(event: Any) -> None:
        payload = event.payload if hasattr(event, "payload") else event
        if isinstance(payload, dict) and payload.get("symbolId") == SYMBOL_ID:
            # Store tick for VWAP/statistics
            from ctrader_openapi.common.models import SpotTick
            tick = SpotTick(
                symbol_id=payload.get("symbolId", SYMBOL_ID),
                symbol_name=sym_name,
                bid=payload.get("bid", 0.0),
                ask=payload.get("ask", 0.0),
                timestamp_ms=payload.get("timestamp", _now_ms()),
                account_id=account_id,
            )
            await store.store_tick(tick)

    hub.on_event(_auto_persist)

    # ── Start monitor ───────────────────────────────────────────────────────
    await monitor.start()
    logger.info("SetupMonitor started with %d setups", len(monitor.list_setups()))

    # ── Admin API ───────────────────────────────────────────────────────────
    app = web.Application()
    app["monitor"] = monitor
    app["hub"] = hub

    async def health(request: web.Request) -> web.Response:
        mon: SetupMonitor = request.app["monitor"]
        return web.json_response({
            "status": "ok",
            "setups": len(mon.list_setups()),
            "timestamp": time.time(),
        })

    async def setups_list(request: web.Request) -> web.Response:
        mon: SetupMonitor = request.app["monitor"]
        return web.json_response(mon.summary())

    async def setups_create(request: web.Request) -> web.Response:
        mon: SetupMonitor = request.app["monitor"]
        body = await request.json()
        name = body.get("name")
        if not name or mon.get(name):
            raise web.HTTPBadRequest(text="Missing or duplicate name")
        conditions = [
            SetupCondition(
                indicator=c["indicator"],
                params=c.get("params", {}),
                op=c.get("op", ">"),
                threshold=c.get("threshold", 0.0),
                rel=c.get("rel"),
                timeframe=c.get("timeframe", "M1"),
            )
            for c in body.get("conditions", [])
        ]
        setup_actions = [
            CallbackAction(fn=lambda ev: _console_action(ev)),
            BusAction(event_type="SETUP", bus=hub.event_bus),
        ]
        if WEBHOOK_URL:
            setup_actions.append(WebhookAction(url=WEBHOOK_URL))
        setup = SetupConfig(
            name=name,
            symbol_id=int(body["symbol_id"]),
            account_id=int(body.get("account_id", account_id)),
            is_live=bool(body.get("is_live", is_live_acct)),
            conditions=conditions,
            actions=setup_actions,
            cooldown_seconds=float(body.get("cooldown_seconds", 60)),
            scan_interval=float(body.get("scan_interval", 5.0)),
            enabled=bool(body.get("enabled", True)),
        )
        mon.register(setup)
        return web.json_response({"created": name})

    async def setups_delete(request: web.Request) -> web.Response:
        mon: SetupMonitor = request.app["monitor"]
        name = request.match_info["name"]
        removed = mon.unregister(name)
        if not removed:
            raise web.HTTPNotFound()
        return web.json_response({"deleted": name})

    app.router.add_get("/health", health)
    app.router.add_get("/api/setups", setups_list)
    app.router.add_post("/api/setups", setups_create)
    app.router.add_delete("/api/setups/{name}", setups_delete)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "localhost", ADMIN_PORT)
    await site.start()
    logger.info("Admin API running on http://localhost:%d", ADMIN_PORT)

    # ── Run forever ─────────────────────────────────────────────────────────
    try:
        await asyncio.Event().wait()
    finally:
        logger.info("Shutting down ...")
        await monitor.stop()
        await hub.disconnect_all()
        await store.close()
        await runner.cleanup()


def _now_ms() -> int:
    return int(time.time() * 1000)


if __name__ == "__main__":
    asyncio.run(main())
