"""Shared auth-layer exceptions.

All exceptions inherit from :class:`AuthError` so callers can catch a single
base type regardless of which backend is active.
"""

from __future__ import annotations


class AuthError(Exception):
    """Base for all auth-layer errors."""


class AuthenticationFailed(AuthError):
    """Bad credentials (password, JWT, Appwrite session)."""


class TokenVaultError(AuthError):
    """Encryption, decryption, or vault I/O failure."""


class AccountLinkError(AuthError):
    """Failed to link or unlink a cTrader account."""


class BackendUnavailable(AuthError):
    """Configured backend is not reachable (Appwrite server down, SQLite locked, etc.)."""


class NotAuthenticated(AuthError):
    """Action requires authentication but no valid session exists."""


class ConfigError(AuthError):
    """Invalid or missing configuration for the auth backend."""
