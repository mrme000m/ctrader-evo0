"""Tests for optional feature layers and feature flags."""

from __future__ import annotations

import pytest

from ctrader_openapi import CTraderHub
from ctrader_openapi.client.connection import MultiAccountConnection, MultiAccountSessionManager
from ctrader_openapi.common.exceptions import FeatureNotAvailable
from ctrader_openapi.features import (
    is_auth_available,
    is_core_available,
    is_indicators_available,
    is_market_data_available,
    is_trading_available,
    normalize_features,
)


def test_normalize_features_defaults() -> None:
    flags = normalize_features(None)
    assert flags == {
        "trading": True,
        "market_data": True,
        "indicators": True,
        "auth": True,
    }


def test_normalize_features_override() -> None:
    flags = normalize_features({"trading": False})
    assert flags["trading"] is False
    assert flags["market_data"] is True


def test_normalize_features_rejects_unknown() -> None:
    with pytest.raises(ValueError, match="Unknown feature flags"):
        normalize_features({"unknown": True})


def test_core_availability() -> None:
    assert is_core_available() is True


def test_trading_availability() -> None:
    assert is_trading_available() is True


def test_market_data_availability() -> None:
    assert is_market_data_available() is True


def test_indicators_availability() -> None:
    # numpy is installed by the dev extra
    assert is_indicators_available() is True


def test_auth_availability() -> None:
    assert is_auth_available() is True


async def test_hub_trading_disabled() -> None:
    hub = CTraderHub(client_id="c", client_secret="s", features={"trading": False})
    assert hub.features["trading"] is False

    with pytest.raises(FeatureNotAvailable, match="Trading features are disabled"):
        await hub.send_order(1, 1, "BUY", 0.1)


async def test_hub_market_data_disabled() -> None:
    hub = CTraderHub(client_id="c", client_secret="s", features={"market_data": False})
    assert hub.features["market_data"] is False

    with pytest.raises(FeatureNotAvailable, match="Market-data features are disabled"):
        await hub.subscribe_spots(1, [1])


def test_connection_market_data_disabled() -> None:
    conn = MultiAccountConnection(
        client_id="c",
        client_secret="s",
        use_live=False,
        event_bus=None,  # type: ignore[arg-type]
        features={"trading": False, "market_data": False},
    )
    with pytest.raises(FeatureNotAvailable, match="Market-data features are disabled"):
        _ = conn.market_data


def test_session_manager_passes_features() -> None:
    mgr = MultiAccountSessionManager(
        client_id="c",
        client_secret="s",
        features={"trading": False, "market_data": False},
    )
    assert mgr.demo.features["trading"] is False
    assert mgr.live.features["market_data"] is False
