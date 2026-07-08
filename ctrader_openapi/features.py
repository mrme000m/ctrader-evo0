"""Feature availability helpers for the optional extra layers.

The package is organised as a thin core plus incremental extras:

* ``ctrader-openapi`` — core connection, protocol, events, config, models
* ``ctrader-openapi[trading]`` — order execution, position management
* ``ctrader-openapi[market-data]`` — live subscriptions, persistence, analytics
* ``ctrader-openapi[indicators]`` — technical indicators (requires numpy)
* ``ctrader-openapi[auth]`` — user identity, token vault, account linking
* ``ctrader-openapi[server]`` — aiohttp dashboard + REST + WebSocket gateway
* ``ctrader-openapi[all]`` — install every layer
"""

from __future__ import annotations

from typing import Any

# Default feature flags. Backwards-compatible: existing code that does not
# pass ``features`` gets the full connection/trading/market-data stack.
DEFAULT_FEATURE_FLAGS: dict[str, bool] = {
    "trading": True,
    "market_data": True,
    "indicators": True,
    "auth": True,
}


def normalize_features(features: dict[str, bool] | None) -> dict[str, bool]:
    """Merge user-supplied feature flags with defaults."""
    flags = dict(DEFAULT_FEATURE_FLAGS)
    if features:
        invalid = set(features) - set(flags)
        if invalid:
            raise ValueError(f"Unknown feature flags: {sorted(invalid)}")
        flags.update(features)
    return flags


def _is_importable(module: str) -> bool:
    try:
        __import__(module)
        return True
    except ImportError:
        return False


def is_core_available() -> bool:
    """The core package is always available when this module can be imported."""
    return True


def is_trading_available() -> bool:
    """Trading layer is pure-Python on top of core — available if files exist."""
    return _is_importable("ctrader_openapi.client.execution")


def is_market_data_available() -> bool:
    """Market-data layer is pure-Python on top of core — available if files exist."""
    return _is_importable("ctrader_openapi.client.market")


def is_indicators_available() -> bool:
    """Indicators require ``numpy`` (declared by ``[indicators]`` / ``[market-data]``)."""
    return _is_importable("numpy")


def is_auth_available() -> bool:
    """Auth layer requires ``bcrypt``, ``PyJWT`` and ``cryptography``."""
    return all(
        _is_importable(pkg)
        for pkg in ("bcrypt", "jwt", "cryptography")
    )


def ensure_feature(feature: str) -> None:
    """Raise ``FeatureNotAvailable`` if ``feature`` is not installed/enabled."""
    from ctrader_openapi.common.exceptions import FeatureNotAvailable

    checks: dict[str, Any] = {
        "trading": is_trading_available,
        "market_data": is_market_data_available,
        "indicators": is_indicators_available,
        "auth": is_auth_available,
    }
    checker = checks.get(feature)
    if checker is None:
        raise FeatureNotAvailable(f"Unknown feature: {feature!r}")
    if not checker():
        extras = {
            "trading": "trading",
            "market_data": "market-data",
            "indicators": "indicators",
            "auth": "auth",
        }
        extra = extras[feature]
        raise FeatureNotAvailable(
            f"{feature.replace('_', ' ').title()} features are not available. "
            f"Install with: pip install ctrader-openapi[{extra}]"
        )
