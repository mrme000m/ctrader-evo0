"""cTrader Open API OAuth 2.0 token persistence, loading, and automatic refresh.

IMPORTANT: These are cTrader Open API protobuf-level access tokens
(exchanged from ``https://openapi.ctrader.com/apps/token``).  They are
consumed by ``ProtoOAAccountAuthReq.accessToken`` over the TCP protocol.

These are NOT Spotware Connect REST tokens.  Do not validate them against
``api.spotware.com/connect/profile`` — that endpoint uses a different token
system and will reject valid cTrader Open API tokens outside the initial
OAuth exchange window.

The cTrader token endpoint returns long-lived access tokens (~30 days) and a
refresh token.  This module stores tokens securely on disk as JSON and can run
a background task that refreshes tokens before they expire.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp

from ctrader_openapi.common.models import TokenData

logger = logging.getLogger(__name__)

# cTrader Open API OAuth token endpoint — NOT a Spotware endpoint.
TOKEN_URL = "https://openapi.ctrader.com/apps/token"


class TokenManager:
    """Manages OAuth 2.0 tokens for a single cTrader application/cTID pair.

    Supports:
    - Loading/saving tokens from a JSON file.
    - Refreshing access tokens before expiry.
    - Auto-refresh background task.
    - Post-refresh callback for propagating new tokens to connection layers.

    Thread/event-loop safety: this class is intended to be used from a single
    asyncio event loop.  External writes to the token file while the process is
    running are overwritten on the next save.
    """

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        token_data: TokenData | None = None,
        on_refresh: Callable[..., Any] | None = None,
    ):
        self._client_id = client_id
        self._client_secret = client_secret
        self._token_data = token_data
        self._on_refresh = on_refresh
        self._refresh_task: asyncio.Task[None] | None = None

    # ── Public accessors ───────────────────────────────────────────────────────

    @property
    def access_token(self) -> str:
        if self._token_data is None:
            raise RuntimeError("No tokens loaded — authenticate first")
        return self._token_data.access_token

    @property
    def refresh_token(self) -> str:
        if self._token_data is None:
            raise RuntimeError("No tokens loaded — authenticate first")
        return self._token_data.refresh_token

    @property
    def has_tokens(self) -> bool:
        return self._token_data is not None

    @property
    def token_data(self) -> TokenData | None:
        return self._token_data

    # ── Persistence ────────────────────────────────────────────────────────────

    def save(self, path: str | Path) -> None:
        """Save tokens to a JSON file, creating parent directories if needed."""
        if self._token_data is None:
            return
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(
            json.dumps(
                {
                    "access_token": self._token_data.access_token,
                    "refresh_token": self._token_data.refresh_token,
                    "expires_at": self._token_data.expires_at,
                },
                indent=2,
            )
        )
        logger.info("Tokens saved to %s", p)

    @classmethod
    def load(
        cls,
        path: str | Path,
        client_id: str,
        client_secret: str,
    ) -> TokenManager:
        """Load tokens from a JSON file.  Returns an empty manager if missing."""
        p = Path(path)
        if not p.exists():
            return cls(client_id, client_secret)
        try:
            data = json.loads(p.read_text())
            token = TokenData(**data)
            return cls(client_id, client_secret, token_data=token)
        except Exception as exc:
            logger.warning("Failed to load tokens from %s: %s", p, exc)
            return cls(client_id, client_secret)

    # ── Refresh ────────────────────────────────────────────────────────────────

    async def refresh(self) -> TokenData:
        """Refresh the access token using the stored refresh token.

        POSTs to ``https://openapi.ctrader.com/apps/token`` (the cTrader Open
        API OAuth endpoint, NOT a Spotware endpoint).  On success the previous
        token pair is invalidated server-side, so callers should persist the
        new tokens immediately and propagate them to every account record
        sharing the original token.
        """
        if self._token_data is None:
            raise RuntimeError("No refresh token available")

        params = {
            "grant_type": "refresh_token",
            "refresh_token": self._token_data.refresh_token,
            "client_id": self._client_id,
            "client_secret": self._client_secret,
        }

        async with aiohttp.ClientSession() as session, session.post(
            TOKEN_URL,
            params=params,
            headers={"Accept": "application/json", "Content-Type": "application/json"},
        ) as resp:
            body: dict[str, Any] = await resp.json()
            if resp.status >= 400:
                raise RuntimeError(
                    f"Token refresh failed: HTTP {resp.status} body={body}"
                )

        access_token = body.get("accessToken") or body.get("access_token")
        if not access_token:
            raise RuntimeError(f"Token refresh failed: missing access_token in body={body}")

        refresh_token = body.get("refreshToken") or body.get("refresh_token", self._token_data.refresh_token)
        expires_in = body.get("expiresIn") or body.get("expires_in", 2_628_000)

        new_token = TokenData(
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=time.time() + expires_in,
        )
        self._token_data = new_token
        logger.info("Token refreshed, expires in %ds", expires_in)

        # Propagate the new token to every registered callback.
        if self._on_refresh is not None:
            try:
                result = self._on_refresh(new_token)
                if asyncio.iscoroutine(result):
                    await result
            except Exception:
                logger.exception("on_refresh callback failed")

        return new_token

    def is_expired(self, buffer_seconds: float = 300) -> bool:
        """Return True if the access token expires within ``buffer_seconds``."""
        if self._token_data is None:
            return True
        return time.time() + buffer_seconds >= self._token_data.expires_at

    # ── Auto refresh ───────────────────────────────────────────────────────────

    async def start_auto_refresh(self, refresh_ahead_seconds: float = 3600) -> None:
        """Start a background task that refreshes tokens before expiry."""
        async def _loop() -> None:
            while True:
                if self._token_data is None:
                    await asyncio.sleep(60)
                    continue
                sleep_time = max(
                    0.0,
                    self._token_data.expires_at - time.time() - refresh_ahead_seconds,
                )
                if sleep_time > 0:
                    logger.info("Token refresh scheduled in %.0fs", sleep_time)
                    await asyncio.sleep(sleep_time)
                try:
                    await self.refresh()
                except Exception as exc:
                    logger.error("Token auto-refresh failed: %s", exc)
                    await asyncio.sleep(60)

        self._refresh_task = asyncio.create_task(_loop())

    async def stop_auto_refresh(self) -> None:
        """Cancel the auto-refresh background task."""
        if self._refresh_task:
            self._refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refresh_task
            self._refresh_task = None
