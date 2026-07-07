"""AuthenticatedHub — identity-scoped cTrader trading façade.

Wraps :class:`~ctrader_openapi.CTraderHub` with user authentication so that
every trading operation is verified against a user session and ownership of
linked accounts.

Modes
-----

``AuthenticatedHub`` works identically in both local and Appwrite mode.
Only the injected backend instances differ — and those are supplied by
:func:`~ctrader_openapi.auth.registry.create_backends`.

Token refresh
-------------

A background asyncio task checks for expired cTrader tokens every 15 minutes
and refreshes them through the standard OAuth token endpoint.  Refreshed
tokens are written back to the encrypted :class:`LocalTokenVault`.

Example
-------

.. code-block:: python

    hub = AuthenticatedHub(
        client_id="...",
        client_secret="...",
    )
    identity, token = await hub.login("user@example.com", "password")
    await hub.link_account(identity.user_id, 45020829, live=False)
    await hub.use_account(identity.user_id, 45020829)
    await hub.connect_all()
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

import aiohttp

from ctrader_openapi import CTraderHub
from ctrader_openapi.auth.common import (
    AccountPreference,
    AuthBackend,
    ConfigStore,
    LinkedAccount,
    LinkStore,
    StateStore,
    UserConfig,
    UserIdentity,
)
from ctrader_openapi.auth.exceptions import (
    AccountLinkError,
    TokenVaultError,
)
from ctrader_openapi.auth.registry import create_backends
from ctrader_openapi.auth.vault import LocalTokenVault

logger = logging.getLogger(__name__)


class AuthenticatedHub:
    """cTrader hub with user authentication and account ownership.

    Parameters
    ----------
    client_id:
        cTrader App Client ID.
    client_secret:
        cTrader App Client Secret.
    auth_backend:
        Pre-configured :class:`AuthBackend`. Created automatically when omitted
        (uses :func:`create_backends` which reads ``CTRADER_AUTH_MODE``).
    link_store:
        Pre-configured :class:`LinkStore`.
    config_store:
        Pre-configured :class:`ConfigStore`.
    state_store:
        Pre-configured :class:`StateStore`.
    vault:
        Pre-configured :class:`LocalTokenVault`.
    transport_type:
        ``"tcp"`` (default) or ``"ws"`` for the underlying cTrader connection.
    token_url:
        cTrader OAuth token endpoint. Defaults to
        ``https://openapi.ctrader.com/apps/token``.
    refresh_interval_seconds:
        How often to check for expired cTrader tokens (default 900, i.e. 15 min).
    """

    def __init__(
        self,
        client_id: str = "",
        client_secret: str = "",
        auth_backend: AuthBackend | None = None,
        link_store: LinkStore | None = None,
        config_store: ConfigStore | None = None,
        state_store: StateStore | None = None,
        vault: LocalTokenVault | None = None,
        transport_type: str = "tcp",
        token_url: str = "https://openapi.ctrader.com/apps/token",
        refresh_interval_seconds: int = 900,
    ):
        if auth_backend is not None:
            assert link_store is not None, "link_store is required when auth_backend is provided"
            assert config_store is not None, "config_store is required when auth_backend is provided"
            assert state_store is not None, "state_store is required when auth_backend is provided"
            self._auth = auth_backend
            self._links = link_store
            self._config_store = config_store
            self._state_store = state_store
            self._vault = vault or LocalTokenVault()
        else:
            self._auth, self._links, self._config_store, self._state_store, self._vault = (
                create_backends(vault=vault)
            )

        self._hub = CTraderHub(
            client_id=client_id,
            client_secret=client_secret,
            transport_type=transport_type,
        )
        self._token_url = token_url
        self._refresh_interval = refresh_interval_seconds
        self._refresh_task: asyncio.Task[None] | None = None
        self._sessions: dict[str, UserIdentity] = {}

    # ── Authentication ────────────────────────────────────────────────────────

    async def register(self, email: str, password: str, name: str = "") -> UserIdentity:
        """Create a new user and return the identity."""
        return await self._auth.register(email, password, name)

    async def login(self, email: str, password: str) -> tuple[UserIdentity, str]:
        """Authenticate and return ``(identity, session_token)``.

        The returned *session_token* should be passed as a Bearer token to the
        REST API or WebSocket gateway.
        """
        identity, token = await self._auth.login(email, password)
        self._sessions[token] = identity
        return identity, token

    async def validate_token(self, token: str) -> UserIdentity | None:
        """Validate a session token.  Returns ``None`` when expired/invalid."""
        identity = await self._auth.validate_token(token)
        if identity is not None:
            self._sessions[token] = identity
        return identity

    async def logout(self, token: str) -> None:
        """Invalidate a session."""
        await self._auth.logout(token)
        self._sessions.pop(token, None)

    # ── Account linking ───────────────────────────────────────────────────────

    async def link_account(
        self,
        user_id: str,
        account_id: int,
        *,
        is_live: bool = False,
        broker_name: str = "",
        account_number: int = 0,
        label: str = "",
    ) -> LinkedAccount:
        """Link a cTrader trading account to a user.

        The account's OAuth tokens must already be stored in the vault
        (e.g. via the OAuth flow).  This method only records the ownership
        relationship.
        """
        existing = await self._links.get_owner(account_id)
        if existing is not None and existing != user_id:
            raise AccountLinkError(
                f"Account {account_id} is already linked to user {existing}"
            )
        import time

        acct = LinkedAccount(
            user_id=user_id,
            account_id=account_id,
            is_live=is_live,
            broker_name=broker_name,
            account_number=account_number,
            label=label,
            linked_at=time.time(),
        )
        await self._links.link_account(acct)
        logger.info("Linked account %d to user %s", account_id, user_id)
        return acct

    async def unlink_account(self, user_id: str, account_id: int) -> bool:
        """Remove a link.  Does **not** delete tokens from the vault."""
        return await self._links.unlink_account(user_id, account_id)

    async def get_linked_accounts(self, user_id: str) -> list[LinkedAccount]:
        """Return every trading account linked to the user."""
        return await self._links.get_linked_accounts(user_id)

    async def get_account_owner(self, account_id: int) -> str | None:
        """Return the user_id that owns *account_id*."""
        return await self._links.get_owner(account_id)

    # ── Trading session (prepare hub with tokens from vault) ──────────────────

    async def use_account(self, user_id: str, account_id: int) -> bool:
        """Load the account's tokens from the vault and register with the hub.

        The account must already be linked to *user_id*.
        """
        owner = await self._links.get_owner(account_id)
        if owner is None:
            raise AccountLinkError(f"Account {account_id} is not linked")
        if owner != user_id:
            raise AccountLinkError(
                f"Account {account_id} belongs to {owner}, not {user_id}"
            )

        token_data = self._vault.load_token(user_id, account_id)
        if token_data is None:
            raise TokenVaultError(f"No token in vault for user={user_id} account={account_id}")

        linked = await self._links.get_linked_accounts(user_id)
        is_live = False
        for la in linked:
            if la.account_id == account_id:
                is_live = la.is_live
                break

        return await self._hub.add_account(
            account_id=account_id,
            access_token=token_data["access_token"],
            is_live=is_live,
        )

    async def use_all_accounts(self, user_id: str) -> dict[int, bool]:
        """Load all linked accounts' tokens from the vault and register them."""
        linked = await self._links.get_linked_accounts(user_id)
        results: dict[int, bool] = {}
        for acct in linked:
            try:
                ok = await self.use_account(user_id, acct.account_id)
                results[acct.account_id] = ok
            except (TokenVaultError, AccountLinkError) as exc:
                logger.warning("Skipping account %d: %s", acct.account_id, exc)
                results[acct.account_id] = False
        return results

    # ── Token vault helpers ───────────────────────────────────────────────────

    def store_token(
        self,
        user_id: str,
        account_id: int,
        access_token: str,
        refresh_token: str,
        expires_at: float = 0.0,
        meta: dict[str, Any] | None = None,
    ) -> None:
        """Encrypt and persist a cTrader token pair in the vault."""
        self._vault.store_token(user_id, account_id, access_token, refresh_token, expires_at, meta)

    def load_token(self, user_id: str, account_id: int) -> dict[str, Any] | None:
        """Decrypt and return a token pair (or ``None``)."""
        return self._vault.load_token(user_id, account_id)

    def delete_token(self, user_id: str, account_id: int) -> bool:
        """Remove an encrypted token from the vault."""
        return self._vault.delete_token(user_id, account_id)

    def list_tokens(self, user_id: str) -> list[dict[str, Any]]:
        """Return metadata for all stored tokens (no decryption)."""
        return self._vault.list_tokens(user_id)

    # ── User config ───────────────────────────────────────────────────────────

    async def get_user_config(self, user_id: str) -> UserConfig:
        """Return the user's application settings."""
        return await self._config_store.get_config(user_id)

    async def save_user_config(self, config: UserConfig) -> None:
        """Persist user configuration."""
        await self._config_store.save_config(config)

    # ── Account preferences ───────────────────────────────────────────────────

    async def get_account_preference(
        self, user_id: str, account_id: int
    ) -> AccountPreference:
        """Return per-account chart layout, favourites, etc."""
        return await self._state_store.get_preference(user_id, account_id)

    async def save_account_preference(self, pref: AccountPreference) -> None:
        """Persist per-account preferences."""
        await self._state_store.save_preference(pref)

    # ── Token refresh ─────────────────────────────────────────────────────────

    async def start_background_refresh(self) -> None:
        """Launch the periodic cTrader token refresh loop."""
        if self._refresh_task is not None:
            return
        self._refresh_task = asyncio.create_task(self._refresh_loop())
        logger.info("Background token refresh started (interval=%ds)", self._refresh_interval)

    async def stop_background_refresh(self) -> None:
        """Cancel the token refresh loop."""
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refresh_task
            self._refresh_task = None
            logger.info("Background token refresh stopped")

    async def _refresh_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self._refresh_interval)
                await self._refresh_expired_tokens()
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.error("Token refresh error: %s", exc)

    async def _refresh_expired_tokens(self) -> None:
        import time as _time

        now = _time.time()
        for entry in self._vault.list_all_tokens():
            user_id = entry["user_id"]
            account_id = entry["account_id"]
            if entry.get("expires_at", 0) > now + 300:
                continue
            token_data = self._vault.load_token(user_id, account_id)
            if token_data is None:
                continue
            refresh_token = token_data.get("refresh_token", "")
            if not refresh_token:
                continue
            try:
                new = await self._do_refresh(refresh_token)
            except Exception as exc:
                logger.warning(
                    "Token refresh failed for user=%s account=%d: %s",
                    user_id,
                    account_id,
                    exc,
                )
                continue
            self._vault.store_token(
                user_id,
                account_id,
                new["access_token"],
                new["refresh_token"],
                new["expires_at"],
            )
            logger.info(
                "Token refreshed for user=%s account=%d",
                user_id,
                account_id,
            )

    async def _do_refresh(self, refresh_token: str) -> dict[str, Any]:
        async with aiohttp.ClientSession() as session, session.get(
            self._token_url,
            params={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
            },
            headers={"Accept": "application/json"},
        ) as resp:
            body = await resp.json()
            if resp.status >= 400:
                raise RuntimeError(f"Token refresh HTTP {resp.status}: {body}")
        access = body.get("accessToken") or body.get("access_token", "")
        refresh = body.get("refreshToken") or body.get("refresh_token", refresh_token)
        expires_in = body.get("expiresIn", body.get("expires_in", 2_628_000))
        import time

        return {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": time.time() + expires_in,
        }

    # ── Hub passthrough ───────────────────────────────────────────────────────

    @property
    def hub(self) -> CTraderHub:
        """The underlying :class:`CTraderHub` for direct access when needed."""
        return self._hub

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._hub, name)
