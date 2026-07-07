"""Abstract base classes for the auth layer.

Two modes, one interface. Every backend implements the four ABCs below.
:class:`AuthenticatedHub` works identically regardless of which concrete
backend is injected.

+-------------------+----------------------+-----------------------+
| ABC               | Local                | Appwrite              |
+===================+======================+=======================+
| :class:`AuthBackend`  | bcrypt + SQLite JWT  | Appwrite Auth (JWT)   |
+-------------------+----------------------+-----------------------+
| :class:`LinkStore`    | SQLite linked_accounts | TablesDB linked_accounts |
+-------------------+----------------------+-----------------------+
| :class:`ConfigStore`  | SQLite user_config   | TablesDB user_config  |
+-------------------+----------------------+-----------------------+
| :class:`StateStore`   | SQLite account_state | TablesDB account_state |
+-------------------+----------------------+-----------------------+
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

# ── Shared data types ─────────────────────────────────────────────────────────


@dataclass(slots=True)
class UserIdentity:
    """Authenticated user identity returned by :meth:`AuthBackend.validate_token`."""

    user_id: str
    email: str = ""
    name: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class LinkedAccount:
    """A cTrader trading account linked to a user."""

    user_id: str
    account_id: int
    is_live: bool = False
    broker_name: str = ""
    account_number: int = 0
    label: str = ""
    linked_at: float = 0.0


@dataclass(slots=True)
class UserConfig:
    """Per-user application configuration."""

    user_id: str
    default_environment: str = "demo"
    preferred_currency: str = "USD"
    settings: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class AccountPreference:
    """Persisted state for a linked account."""

    user_id: str
    account_id: int
    favourite_symbols: list[int] = field(default_factory=list)
    chart_layout: str = ""
    notifications_enabled: bool = True
    extra: dict[str, Any] = field(default_factory=dict)


# ── Abstract backends ─────────────────────────────────────────────────────────


class AuthBackend(ABC):
    """Authentication operations (register, login, token validation)."""

    @abstractmethod
    async def register(self, email: str, password: str, name: str = "") -> UserIdentity:
        """Create a new user account and return the identity."""
        ...

    @abstractmethod
    async def login(self, email: str, password: str) -> tuple[UserIdentity, str]:
        """Authenticate and return ``(identity, session_token)``."""
        ...

    @abstractmethod
    async def validate_token(self, token: str) -> UserIdentity | None:
        """Validate a session token. Returns ``None`` when invalid/expired."""
        ...

    @abstractmethod
    async def logout(self, token: str) -> None:
        """Invalidate a session token."""
        ...

    @abstractmethod
    async def delete_user(self, user_id: str) -> None:
        """Permanently remove a user and all linked data."""
        ...


class LinkStore(ABC):
    """Link cTrader trading accounts to application users."""

    @abstractmethod
    async def link_account(self, account: LinkedAccount) -> None:
        """Associate a cTrader account with a user."""
        ...

    @abstractmethod
    async def unlink_account(self, user_id: str, account_id: int) -> bool:
        """Remove an association. Returns ``True`` if it existed."""
        ...

    @abstractmethod
    async def get_linked_accounts(self, user_id: str) -> list[LinkedAccount]:
        """Return every linked trading account for *user_id*."""
        ...

    @abstractmethod
    async def get_owner(self, account_id: int) -> str | None:
        """Return the **user_id** that owns *account_id* (or ``None``)."""
        ...


class ConfigStore(ABC):
    """Arbitrary per-user application configuration."""

    @abstractmethod
    async def get_config(self, user_id: str) -> UserConfig:
        """Return the config, falling back to defaults when absent."""
        ...

    @abstractmethod
    async def save_config(self, config: UserConfig) -> None:
        """Persist (upsert) user configuration."""
        ...


class StateStore(ABC):
    """Account-level state that is not cTrader token data."""

    @abstractmethod
    async def get_preference(
        self, user_id: str, account_id: int
    ) -> AccountPreference:
        """Return preferences, falling back to defaults when absent."""
        ...

    @abstractmethod
    async def save_preference(self, pref: AccountPreference) -> None:
        """Persist (upsert) account preferences."""
        ...
