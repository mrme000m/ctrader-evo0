"""Transport lifecycle orchestrator for a single cTrader environment.

Extracted from :class:`MultiAccountConnection` so that transport +
reconnection + raw frame dispatch live in a focused class while account
management / trading / event routing stay in the connection.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ctrader_openapi.client.market import MarketDataManager
from ctrader_openapi.client.protocol import CTraderProtocolClient
from ctrader_openapi.client.transport import make_transport
from ctrader_openapi.storage.tick_store import TickStore

logger = logging.getLogger(__name__)


class ConnectionOrchestrator:
    """Owns transport, protocol, and raw reconnection for one environment.

    Parameters
    ----------
    client_id, client_secret:
        OAuth application credentials.
    use_live:
        ``True`` for live environment, ``False`` for demo.
    transport_type:
        ``"tcp"`` or ``"ws"``.
    on_reconnect:
        Optional async callback invoked after a successful reconnect.  The
        transport reconnect logic (transport connect + protocol start) is
        handled internally; the callback should replay authentication and
        subscriptions.
    on_disconnect:
        Optional async callback invoked when the transport disconnects.
    tick_store:
        Optional persistent tick store passed to :class:`MarketDataManager`.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        use_live: bool,
        transport_type: str = "tcp",
        on_reconnect: Any = None,
        on_disconnect: Any = None,
        tick_store: TickStore | None = None,
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._use_live = use_live
        self._transport_type = transport_type
        self._on_reconnect_cb = on_reconnect
        self._tasks: list[asyncio.Task[Any]] = []
        self._lock = asyncio.Lock()

        self._transport = make_transport(
            transport_type,
            use_live,
            on_frame=self._on_frame,
            on_reconnect=self._on_reconnect,
            on_disconnect=on_disconnect,
        )
        self._protocol = CTraderProtocolClient(
            self._transport, client_id, client_secret
        )
        self._market_data = MarketDataManager(
            self._protocol, auto_subscribe=False, tick_store=tick_store
        )

    # ── Properties ───────────────────────────────────────────────────────────

    @property
    def transport(self) -> Any:
        return self._transport

    @property
    def protocol(self) -> CTraderProtocolClient:
        return self._protocol

    @property
    def market_data(self) -> MarketDataManager:
        return self._market_data

    @property
    def is_connected(self) -> bool:
        return self._transport.is_connected

    # ── Lifecycle ────────────────────────────────────────────────────────────

    async def connect(self) -> None:
        """Open transport and start the protocol layer (no auth)."""
        async with self._lock:
            await self._transport.connect()
            await self._protocol.start()
            logger.info(
                "[%s] Transport connected, protocol started",
                "live" if self._use_live else "demo",
            )

    async def disconnect(self) -> None:
        """Close the connection cleanly."""
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        await self._protocol.stop()
        await self._transport.close()
        logger.info(
            "[%s] Connection closed",
            "live" if self._use_live else "demo",
        )

    # ── Transport callbacks ──────────────────────────────────────────────────

    async def _on_reconnect(self) -> None:
        """Called by the transport after a successful reconnect.

        The transport has already re-established the underlying connection;
        we only need to restart the protocol layer (heartbeat loop, etc.)
        and then invoke the application-level callback which replays auth
        and subscriptions.
        """
        async with self._lock:
            await self._protocol.start()
            logger.info(
                "[%s] Transport reconnected, protocol restarted",
                "live" if self._use_live else "demo",
            )
        if self._on_reconnect_cb is not None:
            await self._on_reconnect_cb()

    async def _on_frame(self, raw: bytes) -> None:
        """Called by the transport for every complete protobuf frame."""
        await self._protocol.on_frame(raw)
