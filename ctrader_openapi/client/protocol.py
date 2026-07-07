"""Protocol layer: request/response correlation, heartbeat, two-stage auth.

Wraps the raw ``ctrader_open_api`` protobuf SDK:

* Builds the outer ``ProtoMessage`` envelope around domain payloads.
* Correlates requests and responses via ``clientMsgId``.
* Fans out server-pushed events to type-registered handlers.
* Sends periodic heartbeats to keep the connection alive.
* Detects ``ProtoOAErrorRes`` and raises typed exceptions.

Auth on a TCP connection is a two-stage process:

1. **Application auth** — ``ProtoOAApplicationAuthReq`` with client_id/client_secret.
   Identifies the app to the cTrader server.  Does NOT involve the access_token.

2. **Account auth** — ``ProtoOAAccountAuthReq`` with account_id + access_token.
   The access_token here is the cTrader Open API token from ``openapi.ctrader.com/apps/token``
   (NOT a Spotware Connect token).  Authorizes a specific trading account on the connection.

Both stages happen on the same TCP connection to ``demo.ctraderapi.com:5035``
or ``live.ctraderapi.com:5035``.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import (
    ProtoHeartbeatEvent,
    ProtoMessage,
)
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq,
    ProtoOAAccountLogoutReq,
    ProtoOAApplicationAuthReq,
    ProtoOAErrorRes,
    ProtoOAGetAccountListByAccessTokenReq,
    ProtoOAReconcileReq,
    ProtoOARefreshTokenReq,
    ProtoOATraderReq,
    ProtoOAVersionReq,
)
from ctrader_open_api.protobuf import Protobuf

from ctrader_openapi.client.transport import BaseTransport
from ctrader_openapi.common.constants import HEARTBEAT_INTERVAL_SECONDS

logger = logging.getLogger(__name__)

HandlerFn = Callable[[Any], Awaitable[None]]
REQUEST_TIMEOUT_SECONDS = 30.0


class CTraderProtocolError(Exception):
    """Raised when the server responds with ``ProtoOAErrorRes``."""

    def __init__(
        self,
        error_code: str,
        description: str | None = None,
        retry_after: int | None = None,
    ):
        self.error_code = error_code
        self.description = description
        self.retry_after = retry_after
        super().__init__(f"[{error_code}] {description or ''}")


class CTraderProtocolClient:
    """Asyncio-native protocol client for cTrader Open API.

    ``send()`` returns an ``asyncio.Future`` that resolves when the response
    with a matching ``clientMsgId`` arrives.  Server-pushed events are routed
    to subscribers by ``payloadType``.
    """

    def __init__(
        self,
        transport: BaseTransport,
        client_id: str,
        client_secret: str,
        heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
    ):
        self._transport = transport
        self._client_id = client_id
        self._client_secret = client_secret
        self._heartbeat_interval = heartbeat_interval

        self._handlers: dict[int, set[HandlerFn]] = {}
        self._pending: dict[str, asyncio.Future[Any]] = {}
        self._msg_counter = 0
        self._heartbeat_task: asyncio.Task[None] | None = None

    # ── Lifecycle ──────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """Start the heartbeat loop."""
        if self._heartbeat_task is None:
            self._heartbeat_task = asyncio.create_task(self._heartbeat_loop())

    async def stop(self) -> None:
        """Stop the heartbeat loop and cancel pending request futures."""
        if self._heartbeat_task:
            self._heartbeat_task.cancel()
            try:
                await self._heartbeat_task
            except asyncio.CancelledError:
                pass
            self._heartbeat_task = None
        self.cancel_pending()

    def cancel_pending(self) -> None:
        """Cancel all pending request futures (e.g. on transport disconnect)."""
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.cancel()
        self._pending.clear()

    # ── Send / receive ─────────────────────────────────────────────────────────

    async def send(
        self,
        message: Any,
        client_msg_id: str | None = None,
        _deprecated: bool = False,
    ) -> asyncio.Future[Any]:
        """Send a protobuf request and return a future for its response.

        .. deprecated::
            Prefer :meth:`send_wait` which includes an automatic timeout.
            Bare :meth:`send` returns a Future that blocks forever if the
            server never responds with a matching ``clientMsgId``.

        The caller must ``await`` the returned future to obtain the response.
        If no matching response arrives within the application's chosen
        timeout, the future will block forever unless cancelled externally.
        """
        if not _deprecated:
            logger.warning(
                "CTraderProtocolClient.send() is deprecated: "
                "use send_wait() for built-in timeout protection. "
                "Call send(..., _deprecated=True) to suppress this warning."
            )
        if client_msg_id is None:
            self._msg_counter += 1
            client_msg_id = str(self._msg_counter)

        if hasattr(message, "clientMsgId"):
            message.clientMsgId = client_msg_id

        envelope = ProtoMessage()
        envelope.payloadType = message.payloadType
        envelope.payload = message.SerializeToString()
        envelope.clientMsgId = client_msg_id

        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[client_msg_id] = fut

        await self._transport.send_raw(envelope.SerializeToString())
        return fut

    def subscribe(self, payload_type: int, handler: HandlerFn) -> None:
        """Subscribe an async handler to a payloadType."""
        self._handlers.setdefault(payload_type, set()).add(handler)

    def unsubscribe(self, payload_type: int, handler: HandlerFn) -> None:
        """Unsubscribe a handler from a payloadType."""
        self._handlers.get(payload_type, set()).discard(handler)

    async def on_frame(self, raw: bytes) -> None:
        """Parse a raw frame and route it to pending futures and handlers."""
        proto_msg = ProtoMessage()
        proto_msg.ParseFromString(raw)
        domain_obj = Protobuf.extract(proto_msg)

        # Detect generic error responses and convert to exceptions.
        error_response = self._try_extract_error(domain_obj)

        # Resolve request/response correlation.
        if proto_msg.clientMsgId and proto_msg.clientMsgId in self._pending:
            fut = self._pending.pop(proto_msg.clientMsgId)
            if not fut.done():
                try:
                    if error_response:
                        fut.set_exception(error_response)
                    else:
                        fut.set_result(domain_obj)
                except asyncio.InvalidStateError:
                    pass

        # Fan-out to registered type handlers.
        handlers = list(self._handlers.get(proto_msg.payloadType, set()))
        for handler in handlers:
            asyncio.create_task(self._run_handler(handler, domain_obj))

    @staticmethod
    def _try_extract_error(domain_obj: Any) -> CTraderProtocolError | None:
        """If ``domain_obj`` is a ``ProtoOAErrorRes``, build an exception."""
        if isinstance(domain_obj, ProtoOAErrorRes):
            return CTraderProtocolError(
                error_code=getattr(domain_obj, "errorCode", "UNKNOWN"),
                description=getattr(domain_obj, "description", None),
                retry_after=getattr(domain_obj, "retryAfter", None),
            )
        return None

    async def _run_handler(self, handler: HandlerFn, obj: Any) -> None:
        try:
            await handler(obj)
        except Exception:
            logger.exception("Protocol handler %s failed", handler)

    async def send_heartbeat(self) -> None:
        """Send a single heartbeat envelope."""
        hb = ProtoHeartbeatEvent()
        envelope = ProtoMessage()
        envelope.payloadType = hb.payloadType
        envelope.payload = hb.SerializeToString()
        await self._transport.send_raw(envelope.SerializeToString())

    async def _heartbeat_loop(self) -> None:
        while True:
            await asyncio.sleep(self._heartbeat_interval)
            try:
                await self.send_heartbeat()
            except Exception as exc:
                logger.warning("Heartbeat send failed: %s", exc)

    # ── High-level authentication helpers ──────────────────────────────────────

    # ── Timeout-aware helpers ────────────────────────────────────────────────

    async def send_wait(
        self,
        message: Any,
        client_msg_id: str | None = None,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
    ) -> Any:
        """Send a request and await its response with a deadline.

        Raises ``asyncio.TimeoutError`` if no response arrives in time, or
        ``CTraderProtocolError`` if the server replies with ``ProtoOAErrorRes``.
        """
        fut = await self.send(message, client_msg_id, _deprecated=True)
        return await asyncio.wait_for(fut, timeout=timeout)

    async def authenticate_app(self, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Stage 1: authenticate the application (client_id + client_secret)."""
        req = ProtoOAApplicationAuthReq()
        req.clientId = self._client_id
        req.clientSecret = self._client_secret
        result = await self.send_wait(req, timeout=timeout)
        logger.info("Application authenticated: %s", type(result).__name__)
        return result

    async def get_accounts(self, access_token: str, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Get the list of accounts visible to ``access_token``."""
        req = ProtoOAGetAccountListByAccessTokenReq()
        req.accessToken = access_token
        return await self.send_wait(req, timeout=timeout)

    async def authorize_account(self, account_id: int, access_token: str, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Stage 2: authorize a trading account (account_id + access_token).

        The access_token MUST be a cTrader Open API token from
        ``https://openapi.ctrader.com/apps/token`` — NOT a Spotware token.
        """
        req = ProtoOAAccountAuthReq()
        req.ctidTraderAccountId = account_id
        req.accessToken = access_token
        result = await self.send_wait(req, timeout=timeout)
        logger.info("Account %d authorised", account_id)
        return result

    async def logout_account(self, account_id: int, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Log out a single trading account."""
        req = ProtoOAAccountLogoutReq()
        req.ctidTraderAccountId = account_id
        return await self.send_wait(req, timeout=timeout)

    async def reconcile(self, account_id: int, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Request a snapshot of open positions and pending orders."""
        req = ProtoOAReconcileReq()
        req.ctidTraderAccountId = account_id
        return await self.send_wait(req, timeout=timeout)

    async def refresh_token(self, refresh_token: str, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Refresh an access token via the protobuf endpoint."""
        req = ProtoOARefreshTokenReq()
        req.refreshToken = refresh_token
        return await self.send_wait(req, timeout=timeout)

    async def get_trader(self, account_id: int, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Get trader/account profile information."""
        req = ProtoOATraderReq()
        req.ctidTraderAccountId = account_id
        return await self.send_wait(req, timeout=timeout)

    async def get_version(self, timeout: float = REQUEST_TIMEOUT_SECONDS) -> Any:
        """Get the cTrader server version."""
        req = ProtoOAVersionReq()
        return await self.send_wait(req, timeout=timeout)

    # ── Generic request helpers ────────────────────────────────────────────────

    async def send_request(
        self,
        proto_class_name: str,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        **fields: Any,
    ) -> Any:
        """Dynamically build and send a protobuf request class.

        Useful for messages that don't yet have a dedicated helper method.
        """
        cls = globals().get(proto_class_name)
        if cls is None:
            from ctrader_openapi.client import messages as _msg_mod

            cls = getattr(_msg_mod, proto_class_name, None)
        if cls is None:
            raise KeyError(f"Unknown protobuf message class: {proto_class_name}")
        req = cls()
        for key, value in fields.items():
            if value is None:
                continue
            if isinstance(value, list) and hasattr(getattr(req, key), "extend"):
                getattr(req, key).extend(value)
            else:
                setattr(req, key, value)
        return await self.send_wait(req, timeout=timeout)
