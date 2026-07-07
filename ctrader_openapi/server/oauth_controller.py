"""Web-based OAuth 2.0 controller for cTrader Open API.

This module handles the **browser-facing** OAuth flow only:
building consent URLs, exchanging authorization codes, and
discovering the user's trading accounts via Spotware REST endpoints.

It is deliberately separate from :mod:`ctrader_openapi.client.auth`
which deals with **application-level** token refresh and protobuf auth
(``ProtoOAApplicationAuthReq`` / ``ProtoOAAccountAuthReq``).
"""

from __future__ import annotations

import logging
import random
import string
import time
import urllib.parse
from typing import Any

import aiohttp

from ctrader_openapi.server.config import ServerConfig

logger = logging.getLogger(__name__)


class OAuthController:
    """Manages the web OAuth lifecycle for a single cTrader app.

    This class is stateless aside from the ``ServerConfig`` it is bound to.
    """

    def __init__(self, cfg: ServerConfig):
        self._cfg = cfg

    # ── Step 1: build consent URL ────────────────────────────────────────────

    def build_consent_url(self) -> str:
        """Return the cTrader OAuth consent URL with a fresh CSRF state."""
        state = "".join(random.choices(string.ascii_letters + string.digits, k=32))
        if self._cfg.state_path:
            self._cfg.state_path.write_text(state)
        params = {
            "client_id": self._cfg.client_id,
            "redirect_uri": self._cfg.redirect_uri,
            "scope": self._cfg.scope,
            "product": "web",
            "state": state,
        }
        return f"{self._cfg.authorize_url}?{urllib.parse.urlencode(params)}"

    # ── Step 2: exchange code for token pair ─────────────────────────────────

    async def exchange_code(self, code: str) -> dict[str, Any]:
        """Exchange an authorization code for access/refresh tokens.

        Per the cTrader docs the code exchange is a **GET** request with
        query parameters.  Returns the raw JSON body from the token endpoint.
        Raises ``RuntimeError`` on HTTP >= 400 or missing ``accessToken``.
        """
        body = await _http_get(
            self._cfg.token_url,
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._cfg.redirect_uri,
                "client_id": self._cfg.client_id,
                "client_secret": self._cfg.client_secret,
            },
        )
        access_token = body.get("accessToken") or body.get("access_token")
        if not access_token:
            raise RuntimeError(f"Token exchange failed: {body}")
        return body

    # ── Step 3: REST profile & account discovery ─────────────────────────────

    async def fetch_profile(self, access_token: str) -> dict[str, Any] | None:
        """Fetch the cTID profile via Spotware REST API."""
        return await _spotware_get(
            self._cfg.spotware_profile_url, access_token
        )

    async def fetch_accounts(self, access_token: str) -> list[dict[str, Any]]:
        """Fetch the visible trading accounts via Spotware REST API."""
        data = await _spotware_get(
            self._cfg.spotware_accounts_url, access_token
        )
        return data if isinstance(data, list) else []

    # ── Convenience: full callback handler ───────────────────────────────────

    async def handle_callback(self, code: str, state: str | None, error: str | None) -> dict[str, Any]:
        """Run the complete callback pipeline and return structured metadata.

        Returns a dict with keys:
        - ``access_token``
        - ``refresh_token``
        - ``expires_at``
        - ``profile`` (dict or None)
        - ``accounts`` (list)
        - ``user_id`` (int or None)

        Raises ``RuntimeError`` on token-exchange failure.
        """
        if error:
            raise RuntimeError(f"OAuth error: {error}")
        if not code:
            raise RuntimeError("Missing authorization code")

        expected = (
            self._cfg.state_path.read_text()
            if self._cfg.state_path and self._cfg.state_path.exists()
            else None
        )
        if not expected or state != expected:
            raise RuntimeError("Invalid state parameter")
        try:
            self._cfg.state_path.unlink()
        except Exception:
            pass

        if self._cfg.missing_credentials():
            raise RuntimeError("Missing client credentials")

        body = await self.exchange_code(code)
        access_token = body.get("accessToken") or body.get("access_token")
        refresh_token = body.get("refreshToken") or body.get("refresh_token", "")
        expires_at = time.time() + body.get("expiresIn", body.get("expires_in", 2_628_000))

        profile = await self.fetch_profile(access_token)
        user_id = profile.get("userId") if profile else None

        try:
            discovered = await self.fetch_accounts(access_token)
        except Exception as exc:
            logger.warning("Account discovery failed: %s", exc)
            discovered = []

        return {
            "access_token": access_token,
            "refresh_token": refresh_token,
            "expires_at": expires_at,
            "profile": profile,
            "accounts": discovered,
            "user_id": user_id,
        }


# ── Low-level HTTP helpers ───────────────────────────────────────────────────


async def _http_get(url: str, params: dict[str, Any]) -> dict[str, Any]:
    """GET *url* with *params* serialized as a query string.

    Matches the cTrader docs which specify GET with query parameters for
    both authorization-code exchange and token refresh.
    """
    async with aiohttp.ClientSession() as session, session.get(
        url,
        params=params,
        headers={"Accept": "application/json", "Content-Type": "application/json"},
    ) as resp:
        body = await resp.json()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {body}")
        return body


async def _spotware_get(
    url: str, access_token: str
) -> dict[str, Any] | None:
    try:
        async with aiohttp.ClientSession() as session:
            full = f"{url}?access_token={access_token}"
            async with session.get(
                full, timeout=aiohttp.ClientTimeout(total=15)
            ) as resp:
                body = await resp.json()
                if resp.status == 200:
                    return body.get("data")
                logger.warning("Spotware HTTP %s: %s", resp.status, body)
                return None
    except Exception as exc:
        logger.warning("Spotware request failed: %s", exc)
        return None


__all__ = ["OAuthController"]
