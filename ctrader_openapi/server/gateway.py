"""WebSocket event gateway for real-time multi-account broadcasting.

Any client connecting to ``/ws/events`` receives a JSON stream of all trading
events from every authorized account on both demo and live shared connections.
Events are tagged with ``environment`` and ``accountId`` so the consumer can
demultiplex them safely.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from aiohttp import WSMsgType, web

from ctrader_openapi.client.connection import MultiAccountSessionManager
from ctrader_openapi.common.models import StreamEvent
from ctrader_openapi.server.accounts import AccountStore

logger = logging.getLogger(__name__)


class EventGateway:
    """Manages WebSocket clients and fans out StreamEvents to them."""

    def __init__(
        self,
        manager: MultiAccountSessionManager,
        store: AccountStore,
    ):
        self._manager = manager
        self._store = store
        self._clients: set[web.WebSocketResponse] = set()
        self._subscriber_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()

    async def start(self) -> None:
        if self._subscriber_task is not None:
            return
        self._subscriber_task = asyncio.create_task(self._forward_loop())
        logger.info("WebSocket event gateway started")

    async def stop(self) -> None:
        if self._subscriber_task:
            self._subscriber_task.cancel()
            try:
                await self._subscriber_task
            except asyncio.CancelledError:
                pass
            self._subscriber_task = None
        for ws in list(self._clients):
            await ws.close(code=1001, message=b"Server shutting down")
        self._clients.clear()
        logger.info("WebSocket event gateway stopped")

    async def handle(self, request: web.Request) -> web.WebSocketResponse:
        ws = web.WebSocketResponse(heartbeat=30.0)
        await ws.prepare(request)

        async with self._lock:
            self._clients.add(ws)
        logger.info("WebSocket client connected (%d total)", len(self._clients))

        await self._send_json(ws, {
            "type": "CONNECTED",
            "message": "Subscribed to all account events; warming up cTrader connections...",
            "clients": len(self._clients),
        })

        await self._warmup_manager()

        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    try:
                        data = json.loads(msg.data)
                        await self._handle_client_message(ws, data)
                    except Exception as exc:
                        logger.warning("WS client message error: %s", exc)
                elif msg.type in (WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
        except Exception as exc:
            logger.warning("WebSocket client loop error: %s", exc)
        finally:
            async with self._lock:
                self._clients.discard(ws)
            logger.info("WebSocket client disconnected (%d remaining)", len(self._clients))
        return ws

    async def _forward_loop(self) -> None:
        queue: asyncio.Queue[StreamEvent] = asyncio.Queue()

        async def _handler(event: StreamEvent) -> None:
            await queue.put(event)

        self._manager.event_bus.subscribe(StreamEvent, _handler)
        try:
            while True:
                event = await queue.get()
                await self._broadcast(event)
        except asyncio.CancelledError:
            raise
        finally:
            self._manager.event_bus.unsubscribe(StreamEvent, _handler)

    async def _broadcast(self, event: StreamEvent) -> None:
        payload = self._serialize(event)
        self._log_event(event, payload)
        dead: set[web.WebSocketResponse] = set()
        async with self._lock:
            clients = list(self._clients)
        for ws in clients:
            if not await self._send_json(ws, payload):
                dead.add(ws)
        if dead:
            async with self._lock:
                self._clients -= dead
            for ws in dead:
                try:
                    await ws.close()
                except Exception:
                    pass

    def _log_event(self, event: StreamEvent, payload: dict[str, Any]) -> None:
        """Echo events to the terminal so there is visible activity."""
        if event.event_type == "SPOT":
            # Spot ticks are high-frequency: log at debug only.
            logger.debug(
                "[%s][#%d] %s %s B:%s A:%s",
                event.environment,
                event.account_id,
                event.event_type,
                payload.get("data", {}).get("symbolName", ""),
                payload.get("data", {}).get("bid", ""),
                payload.get("data", {}).get("ask", ""),
            )
            return
        logger.info(
            "[%s][#%d] %s %s",
            event.environment,
            event.account_id,
            event.event_type,
            self._event_summary(event, payload),
        )

    @staticmethod
    def _event_summary(event: StreamEvent, payload: dict[str, Any]) -> str:
        d = payload.get("data", {})
        if event.event_type == "EXECUTION":
            return f"{d.get('executionType', '')} {d.get('side', '')} {d.get('symbolName', '')}"
        if event.event_type == "TRADER_UPDATE":
            bal = d.get("balance")
            eq = d.get("equity")
            bal_s = f"{bal:.2f}" if bal is not None else "—"
            eq_s = f"{eq:.2f}" if eq is not None else "—"
            return f"balance={bal_s} equity={eq_s}"
        if event.event_type == "ORDER_ERROR":
            return f"{d.get('errorCode', '')}"
        if event.event_type == "ACCOUNT_AUTH":
            return d.get("status", "")
        if event.event_type == "ACCOUNT_DISCONNECT":
            return d.get("reason", "")
        if event.event_type == "TOKEN_INVALIDATED":
            return d.get("reason", "")
        return ""

    async def _send_json(
        self, ws: web.WebSocketResponse, payload: dict[str, Any]
    ) -> bool:
        try:
            await ws.send_str(json.dumps(payload, default=str))
            return True
        except Exception:
            return False

    def _serialize(self, event: StreamEvent) -> dict[str, Any]:
        return {
            "type": event.event_type,
            "environment": event.environment,
            "accountId": event.account_id,
            "timestamp": event.timestamp,
            "data": event.payload,
        }

    async def _warmup_manager(self) -> None:
        for is_live in (False, True):
            conn = self._manager.get_connection(is_live)
            if not conn.is_connected:
                try:
                    await conn.connect()
                except Exception as exc:
                    logger.debug("Warmup connect %s failed: %s", is_live, exc)

        saved = self._store.list_accounts()
        for meta in saved:
            account_id = int(meta["accountId"])
            is_live = bool(meta.get("live"))
            conn = self._manager.get_connection(is_live)
            if account_id in conn.accounts:
                continue
            full = self._store.get_account(account_id)
            if full and full.get("access_token"):
                await self._manager.add_account(
                    account_id=account_id,
                    access_token=full["access_token"],
                    is_live=is_live,
                    metadata={
                        k: meta.get(k)
                        for k in (
                            "brokerName",
                            "brokerTitle",
                            "depositCurrency",
                            "accountNumber",
                            "accountStatus",
                            "traderAccountType",
                        )
                    },
                )

    async def _handle_client_message(
        self, ws: web.WebSocketResponse, data: dict[str, Any]
    ) -> None:
        action = data.get("action")
        if action == "ping":
            await self._send_json(ws, {"type": "PONG"})
        elif action == "subscribe_spots":
            account_id = int(data.get("account_id", 0))
            symbol_ids = [int(s) for s in data.get("symbol_ids", [])]
            is_live = bool(data.get("is_live", False))
            if account_id and symbol_ids:
                await self._manager.subscribe_spots(account_id, symbol_ids, is_live)
                await self._send_json(
                    ws,
                    {
                        "type": "SUBSCRIBED",
                        "accountId": account_id,
                        "symbolIds": symbol_ids,
                    },
                )
        elif action == "status":
            demo = self._manager.get_connection(False)
            live = self._manager.get_connection(True)
            await self._send_json(
                ws,
                {
                    "type": "STATUS",
                    "demoConnected": demo.is_connected,
                    "liveConnected": live.is_connected,
                    "demoAccounts": list(demo.accounts),
                    "liveAccounts": list(live.accounts),
                },
            )
