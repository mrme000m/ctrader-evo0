"""Raw transport layer: TLS TCP with length-prefix framing and WebSocket.

The official cTrader endpoints expose the same protobuf protocol over two
transport flavors:

* TLS TCP on port 5035 with a 4-byte big-endian length prefix.
* WebSocket (recommended ``wss://``) on port 5036 with protobuf binary frames.

Both are supported here so foundation users can choose whichever fits their
infrastructure.  TCP is the default because it is universally supported by the
official ``ctrader_open_api`` SDK examples.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
import struct
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any

import aiohttp

from ctrader_openapi.common.constants import (
    DEMO_HOST,
    HEARTBEAT_INTERVAL_SECONDS,
    LIVE_HOST,
    MAX_RECONNECT_DELAY_SECONDS,
    PORT,
)

logger = logging.getLogger(__name__)

_FRAME_HEADER = struct.Struct(">I")  # 4-byte big-endian length prefix

FrameHandler = Callable[[bytes], Awaitable[None]]
ReconnectHandler = Callable[[], Awaitable[None]]


class BaseTransport(ABC):
    """Abstract transport interface."""

    @abstractmethod
    async def connect(self) -> None: ...

    @abstractmethod
    async def send_raw(self, data: bytes) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @property
    @abstractmethod
    def is_connected(self) -> bool: ...


DisconnectHandler = Callable[[], Awaitable[None]] | None


class AsyncTcpTransport(BaseTransport):
    """SSL/TCP transport with 4-byte length-prefix framing and auto-reconnect.

    Parameters
    ----------
    host, port:
        Target endpoint (e.g. ``demo.ctraderapi.com``, ``5035``).
    on_frame:
        Async callback invoked for every complete protobuf frame.
    on_reconnect:
        Optional async callback invoked after a successful reconnect.  The
        protocol layer uses this to replay authentication and subscriptions.
    heartbeat_interval:
        Seconds between transport-level keepalives.  cTrader drops idle
        connections after ~10s, so the default is safely under that.
    """

    def __init__(
        self,
        host: str,
        port: int,
        on_frame: FrameHandler,
        heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
        on_reconnect: ReconnectHandler | None = None,
        on_disconnect: DisconnectHandler = None,
        connect_timeout: float = 10.0,
    ):
        self._host = host
        self._port = port
        self._on_frame = on_frame
        self._heartbeat_interval = heartbeat_interval
        self._on_reconnect = on_reconnect
        self._on_disconnect = on_disconnect
        self._connect_timeout = connect_timeout

        self._send_queue: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._connected = False
        self._closing = False
        self._reconnecting = False
        self._reconnect_delay = 1.0

    @property
    def is_connected(self) -> bool:
        return self._connected and self._writer is not None and not self._writer.is_closing()

    async def connect(self) -> None:
        """Open the TLS connection and start I/O loops."""
        await self._shutdown_tasks()

        context = ssl.create_default_context()
        self._reader, self._writer = await asyncio.wait_for(
            asyncio.open_connection(self._host, self._port, ssl=context),
            timeout=self._connect_timeout,
        )
        self._connected = True
        self._closing = False
        self._reconnecting = False
        self._reconnect_delay = 1.0

        self._tasks.append(asyncio.create_task(self._read_loop(self._reader)))
        self._tasks.append(asyncio.create_task(self._write_loop()))
        logger.info("TCP connected to %s:%d", self._host, self._port)

    async def send_raw(self, data: bytes) -> None:
        """Queue a framed payload for sending."""
        frame = _FRAME_HEADER.pack(len(data)) + data
        await self._send_queue.put(frame)

    async def close(self) -> None:
        """Close the connection and stop all background tasks."""
        self._closing = True
        self._connected = False
        await self._send_queue.put(None)
        await self._shutdown_tasks()
        if self._writer is not None:
            try:
                self._writer.close()
                await self._writer.wait_closed()
            except Exception:
                pass
            self._writer = None
        self._reader = None

    def request_reconnect(self) -> None:
        """Signal the transport that the next layer detected a disconnect."""
        if self._reconnecting or self._closing:
            return
        self._reconnecting = True
        self._connected = False
        asyncio.create_task(self._reconnect())

    # ── Internal loops ─────────────────────────────────────────────────────────

    async def _read_loop(self, reader: asyncio.StreamReader) -> None:
        try:
            while True:
                header = await reader.readexactly(4)
                length = _FRAME_HEADER.unpack(header)[0]
                payload = await reader.readexactly(length)
                await self._on_frame(payload)
        except asyncio.CancelledError:
            raise
        except (asyncio.IncompleteReadError, ConnectionResetError, OSError) as exc:
            logger.warning("TCP read error on %s:%d: %s", self._host, self._port, exc)
            if not self._closing:
                if self._on_disconnect is not None:
                    try:
                        await self._on_disconnect()
                    except Exception:
                        logger.exception("TCP on_disconnect callback failed")
                self.request_reconnect()

    async def _write_loop(self) -> None:
        try:
            while True:
                frame = await self._send_queue.get()
                if frame is None:
                    return
                if self._writer and not self._writer.is_closing():
                    self._writer.write(frame)
                    await self._writer.drain()
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError) as exc:
            logger.warning("TCP write error on %s:%d: %s", self._host, self._port, exc)
            if not self._closing:
                if self._on_disconnect is not None:
                    try:
                        await self._on_disconnect()
                    except Exception:
                        logger.exception("TCP on_disconnect callback failed")
                self.request_reconnect()

    async def _shutdown_tasks(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()

    async def _reconnect(self) -> None:
        while not self._closing and not self._connected:
            logger.info(
                "Reconnecting to %s:%d in %.1fs...",
                self._host, self._port, self._reconnect_delay,
            )
            await asyncio.sleep(self._reconnect_delay)
            self._reconnect_delay = min(
                self._reconnect_delay * 2, MAX_RECONNECT_DELAY_SECONDS
            )
            try:
                await self.connect()
                if self._on_reconnect is not None:
                    try:
                        await self._on_reconnect()
                    except Exception as exc:
                        logger.warning("Reconnect callback failed: %s", exc)
                return
            except (ConnectionError, OSError) as exc:
                logger.warning("Reconnect to %s:%d failed: %s", self._host, self._port, exc)


class AsyncWsTransport(BaseTransport):
    """WebSocket transport using binary protobuf frames.

    Connects to ``wss://host:5036`` and expects ``msg.type == BINARY`` payloads
    that contain raw protobuf bytes.  The WebSocket protocol itself handles
    framing and keepalive pings.
    """

    def __init__(
        self,
        url: str,
        on_frame: FrameHandler,
        heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
        on_reconnect: ReconnectHandler | None = None,
        on_disconnect: DisconnectHandler = None,
        connect_timeout: float = 10.0,
    ):
        self._url = url
        self._on_frame = on_frame
        self._heartbeat_interval = heartbeat_interval
        self._on_reconnect = on_reconnect
        self._on_disconnect = on_disconnect
        self._connect_timeout = connect_timeout
        self._ws: Any = None
        self._session: Any = None
        self._tasks: list[asyncio.Task[None]] = []
        self._connected = False
        self._closing = False
        self._reconnecting = False
        self._reconnect_delay = 1.0

    @property
    def is_connected(self) -> bool:
        return self._connected and self._ws is not None and not self._ws.closed

    async def connect(self) -> None:
        """Open the WebSocket and start the read loop."""
        await self._shutdown_tasks()
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession()
        self._ws = await asyncio.wait_for(
            self._session.ws_connect(
                self._url,
                protocols=["binary", "null"],
                heartbeat=self._heartbeat_interval,
                autoping=True,
            ),
            timeout=self._connect_timeout,
        )
        self._connected = True
        self._closing = False
        self._reconnecting = False
        self._reconnect_delay = 1.0
        self._tasks.append(asyncio.create_task(self._read_loop()))
        logger.info("WebSocket connected to %s", self._url)

    async def send_raw(self, data: bytes) -> None:
        """Send a binary frame."""
        if self._ws and not self._ws.closed:
            await self._ws.send_bytes(data)

    async def close(self) -> None:
        """Close the WebSocket and the aiohttp session."""
        self._closing = True
        self._connected = False
        await self._shutdown_tasks()
        if self._ws:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        if self._session:
            await self._session.close()
            self._session = None

    def request_reconnect(self) -> None:
        """Signal the transport to reconnect the WebSocket."""
        if self._reconnecting or self._closing:
            return
        self._reconnecting = True
        self._connected = False
        asyncio.create_task(self._reconnect())

    async def _reconnect(self) -> None:
        """Reconnect with exponential backoff."""
        while not self._closing and not self._connected:
            logger.info(
                "WebSocket reconnecting to %s in %.1fs...",
                self._url, self._reconnect_delay,
            )
            await asyncio.sleep(self._reconnect_delay)
            self._reconnect_delay = min(
                self._reconnect_delay * 2, MAX_RECONNECT_DELAY_SECONDS
            )
            try:
                await self.connect()
                if self._on_reconnect is not None:
                    try:
                        await self._on_reconnect()
                    except Exception as exc:
                        logger.warning("WebSocket reconnect callback failed: %s", exc)
                return
            except (ConnectionError, OSError, aiohttp.ClientError) as exc:
                logger.warning("WebSocket reconnect to %s failed: %s", self._url, exc)

    async def _read_loop(self) -> None:
        try:
            assert self._ws is not None
            async for msg in self._ws:
                if msg.type == aiohttp.WSMsgType.BINARY:
                    await self._on_frame(msg.data)
                elif msg.type in (
                    aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR,
                ):
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("WebSocket read error on %s: %s", self._url, exc)
        finally:
            self._connected = False
            if not self._closing:
                if self._on_disconnect is not None:
                    try:
                        await self._on_disconnect()
                    except Exception:
                        logger.exception("WebSocket on_disconnect callback failed")
                self.request_reconnect()

    async def _shutdown_tasks(self) -> None:
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
            self._tasks.clear()


# ── Convenience constructors ────────────────────────────────────────────────


def make_transport(
    mode: str,
    use_live: bool,
    on_frame: FrameHandler,
    on_reconnect: ReconnectHandler | None = None,
    on_disconnect: DisconnectHandler = None,
    connect_timeout: float = 10.0,
) -> BaseTransport:
    """Build the appropriate transport for ``mode`` and environment."""
    host = LIVE_HOST if use_live else DEMO_HOST
    if mode.lower() in ("tcp", "ssl"):
        return AsyncTcpTransport(
            host, PORT, on_frame,
            on_reconnect=on_reconnect,
            on_disconnect=on_disconnect,
            connect_timeout=connect_timeout,
        )
    if mode.lower() == "ws":
        from ctrader_openapi.common.constants import DEMO_WS_URL, LIVE_WS_URL

        url = LIVE_WS_URL if use_live else DEMO_WS_URL
        return AsyncWsTransport(
            url, on_frame,
            on_reconnect=on_reconnect,
            on_disconnect=on_disconnect,
            connect_timeout=connect_timeout,
        )
    raise ValueError(f"Unsupported transport mode: {mode}")
