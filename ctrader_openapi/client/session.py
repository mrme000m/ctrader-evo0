"""Single-account session orchestrator.

For applications that only need one account, :class:`CTraderSession` wires
transport, protocol, token refresh, market data, and execution together in a
single high-level object.

Auth flow (all over TCP to ``ctraderapi.com:5035``):

1. ``authenticate_app()`` — client_id + client_secret (app identity)
2. ``authorize_account()`` — account_id + access_token (trading access)
   The access_token is a cTrader Open API token from
   ``https://openapi.ctrader.com/apps/token``.
3. ``reconcile()`` — fetch open positions and orders
4. ``load_symbols()`` — populate the symbol cache
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ctrader_openapi.client.auth import TokenData, TokenManager
from ctrader_openapi.client.events import AsyncEventBus
from ctrader_openapi.client.execution import ExecutionManager
from ctrader_openapi.client.market import Bar, MarketDataManager, SpotTick
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.client.series import SeriesRegistry
from ctrader_openapi.client.transport import make_transport
from ctrader_openapi.storage.tick_store import TickStore

logger = logging.getLogger(__name__)


class CTraderSession:
    """High-level orchestrator that wires all client layers for one account."""

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        access_token: str,
        refresh_token: str,
        account_id: int,
        use_live: bool = False,
        transport_type: str = "tcp",
        token_store_path: str | None = None,
        expires_at: float = 0,
        tick_store: TickStore | None = None,
    ):
        self._use_live = use_live
        self._transport_type = transport_type
        self.account_id = account_id
        self._token_store_path = token_store_path

        # Token manager
        if token_store_path:
            loaded = TokenManager.load(token_store_path, client_id, client_secret)
            self._token_manager = loaded if loaded.has_tokens else TokenManager(
                client_id,
                client_secret,
                TokenData(access_token, refresh_token, expires_at or 0),
            )
            if not loaded.has_tokens:
                self._token_manager.save(token_store_path)
        else:
            self._token_manager = TokenManager(
                client_id,
                client_secret,
                TokenData(access_token, refresh_token, expires_at or 0),
            )

        # Buses
        self.tick_bus: asyncio.Queue[SpotTick] = asyncio.Queue(maxsize=10_000)
        self.bar_bus: asyncio.Queue[Bar] = asyncio.Queue(maxsize=5_000)
        self.depth_bus: asyncio.Queue[Any] = asyncio.Queue(maxsize=5_000)
        self.series_registry = SeriesRegistry()
        self.event_bus = AsyncEventBus()

        # Transport + protocol
        self._transport = make_transport(
            transport_type, use_live, self._on_frame, self.on_reconnect
        )
        self._protocol = CTraderProtocolClient(
            self._transport, client_id, client_secret
        )

        # Market data
        self._market_data = MarketDataManager(self._protocol, tick_store=tick_store)
        self._market_data._emit = self._emit_market_event

        # Execution (rate-limited internally; risk checks moved to framework level)
        self._execution = ExecutionManager(self._protocol, self._market_data)

        self._tasks: list[asyncio.Task[None]] = []

    # ── Properties ─────────────────────────────────────────────────────────────

    @property
    def transport(self) -> Any:
        return self._transport

    @property
    def protocol(self) -> CTraderProtocolClient:
        return self._protocol

    @property
    def token_manager(self) -> TokenManager:
        return self._token_manager

    @property
    def market_data(self) -> MarketDataManager:
        return self._market_data

    @property
    def execution(self) -> ExecutionManager:
        return self._execution

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    async def start(self) -> None:
        await self._transport.connect()
        await self._protocol.start()
        await self._protocol.authenticate_app()

        if self._token_manager.is_expired(buffer_seconds=300):
            try:
                await self._token_manager.refresh()
                if self._token_store_path:
                    self._token_manager.save(self._token_store_path)
            except Exception as exc:
                logger.warning("Pre-start token refresh failed: %s", exc)

        await self._protocol.authorize_account(
            self.account_id, self._token_manager.access_token
        )
        await self._protocol.reconcile(self.account_id)
        await self._market_data.load_symbols(self.account_id)

        # Start bus pumps
        self._tasks.append(asyncio.create_task(self._pump_bus(self.tick_bus)))
        self._tasks.append(asyncio.create_task(self._pump_bus(self.bar_bus)))
        self._tasks.append(asyncio.create_task(self._pump_bus(self.depth_bus)))

        await self._token_manager.start_auto_refresh()
        logger.info("Session started for account %d", self.account_id)

    async def stop(self) -> None:
        await self._token_manager.stop_auto_refresh()
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        await self._protocol.stop()
        await self._transport.close()
        logger.info("Session stopped")

    async def close(self) -> None:
        await self.stop()

    async def on_reconnect(self) -> None:
        await self._protocol.authenticate_app()
        await self._protocol.authorize_account(
            self.account_id, self._token_manager.access_token
        )
        await self._protocol.reconcile(self.account_id)
        await self._market_data.replay_subscriptions(self.account_id)
        logger.info("Reconnected and re-subscribed")

    # ── Helpers ────────────────────────────────────────────────────────────────

    async def _on_frame(self, raw: bytes) -> None:
        await self._protocol.on_frame(raw)

    async def _emit_market_event(self, event: Any) -> None:
        if isinstance(event, SpotTick):
            await self.tick_bus.put(event)
        elif isinstance(event, Bar):
            await self.bar_bus.put(event)
        else:
            await self.depth_bus.put(event)

    async def _pump_bus(self, queue: asyncio.Queue) -> None:
        while True:
            item = await queue.get()
            if isinstance(item, Bar):
                self.series_registry.update(
                    item.symbol_id, item.period,
                    {
                        "open": item.open,
                        "high": item.high,
                        "low": item.low,
                        "close": item.close,
                        "volume": item.volume,
                        "timestamp_ms": item.timestamp_ms,
                    },
                )
            await self.event_bus.publish(item)
            queue.task_done()
