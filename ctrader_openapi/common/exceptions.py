"""Shared exceptions used across all package layers."""

from __future__ import annotations


class CTraderOpenAPIError(Exception):
    """Base exception for the ctrader-openapi package."""


class FeatureNotAvailable(CTraderOpenAPIError):
    """Raised when a feature is used without installing the required extras.

    Example
    -------
    >>> from ctrader_openapi import CTraderHub
    >>> hub = CTraderHub(client_id="...", client_secret="...", features={"trading": False})
    >>> await hub.send_order(...)
    FeatureNotAvailable: Trading features are disabled. Install with: pip install ctrader-openapi[trading]
    """
