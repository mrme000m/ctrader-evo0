"""Centralized protobuf message imports and payload-type registry.

All protobuf classes from the official ``ctrader_open_api`` SDK are imported
once at module level here.  Other modules should import from this module
instead of calling ``importlib.import_module()`` per message, which adds
~5ms overhead per call at scale.

The :data:`MESSAGE_REGISTRY` maps ``payloadType`` integers to their protobuf
classes so event dispatch can resolve types in O(1) without dynamic imports.
"""

from __future__ import annotations

import contextlib

# ── Common messages (envelope + heartbeat) ──────────────────────────────────
from ctrader_open_api.messages.OpenApiCommonMessages_pb2 import (
    ProtoHeartbeatEvent,
    ProtoMessage,
)

# ── Trade / auth / event messages ────────────────────────────────────────────
from ctrader_open_api.messages.OpenApiMessages_pb2 import (
    ProtoOAAccountAuthReq,
    ProtoOAAccountAuthRes,
    ProtoOAAccountDisconnectEvent,
    ProtoOAAccountLogoutReq,
    ProtoOAAccountsTokenInvalidatedEvent,
    ProtoOAAmendOrderReq,
    ProtoOAAmendPositionSLTPReq,
    ProtoOAClientDisconnectEvent,
    ProtoOATrailingSLChangedEvent,
    ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes,
    ProtoOACancelOrderReq,
    ProtoOAClosePositionReq,
    ProtoOADealListReq,
    ProtoOADealListRes,
    ProtoOADepthEvent,
    ProtoOAErrorRes,
    ProtoOAExecutionEvent,
    ProtoOAExpectedMarginReq,
    ProtoOAGetAccountListByAccessTokenReq,
    ProtoOAGetPositionUnrealizedPnLReq,
    ProtoOAGetTickDataReq,
    ProtoOAGetTrendbarsReq,
    ProtoOAMarginChangedEvent,
    ProtoOANewOrderReq,
    ProtoOAOrderDetailsReq,
    ProtoOAOrderDetailsRes,
    ProtoOAOrderErrorEvent,
    ProtoOAOrderListReq,
    ProtoOAOrderListRes,
    ProtoOAReconcileReq,
    ProtoOAReconcileRes,
    ProtoOARefreshTokenReq,
    ProtoOASpotEvent,
    ProtoOASubscribeDepthQuotesReq,
    ProtoOASubscribeLiveTrendbarReq,
    ProtoOASubscribeSpotsReq,
    ProtoOASymbolByIdReq,
    ProtoOASymbolChangedEvent,
    ProtoOASymbolsListReq,
    ProtoOATraderReq,
    ProtoOATraderRes,
    ProtoOATraderUpdatedEvent,
    ProtoOAUnsubscribeDepthQuotesReq,
    ProtoOAUnsubscribeLiveTrendbarReq,
    ProtoOAUnsubscribeSpotsReq,
    ProtoOAVersionReq,
    ProtoOAVersionRes,
)

# ── Model-level enums ────────────────────────────────────────────────────────
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
    ProtoOADealStatus,
    ProtoOAExecutionType,
    ProtoOAOrderStatus,
    ProtoOAOrderType,
    ProtoOATimeInForce,
    ProtoOATradeSide,
    ProtoOATrendbarPeriod,
)

# ── Payload-type → class registry ────────────────────────────────────────────

_EVENT_CLASSES: list[type] = [
    ProtoOASpotEvent,
    ProtoOADepthEvent,
    ProtoOASymbolChangedEvent,
    ProtoOAExecutionEvent,
    ProtoOAOrderErrorEvent,
    ProtoOATraderUpdatedEvent,
    ProtoOAMarginChangedEvent,
    ProtoOAAccountDisconnectEvent,
    ProtoOAAccountsTokenInvalidatedEvent,
    ProtoOAClientDisconnectEvent,
    ProtoOATrailingSLChangedEvent,
    ProtoHeartbeatEvent,
    ProtoOAErrorRes,
]

MESSAGE_REGISTRY: dict[int, type] = {}
for _cls in _EVENT_CLASSES:
    with contextlib.suppress(Exception):
        MESSAGE_REGISTRY[_cls().payloadType] = _cls
del _cls


def get_message_class(payload_type: int) -> type | None:
    """Return the protobuf class for a payload type, or ``None``."""
    return MESSAGE_REGISTRY.get(payload_type)


def get_payload_type(message_name: str) -> int:
    """Return the payload type for a message class by name."""
    cls = globals().get(message_name)
    if cls is None:
        raise KeyError(f"Unknown protobuf message: {message_name}")
    return cls().payloadType


def get_enum_value(enum_name: str, member_name: str) -> int:
    """Return the integer value of a protobuf enum member."""
    cls = globals().get(enum_name)
    if cls is None:
        raise KeyError(f"Unknown protobuf enum: {enum_name}")
    return int(cls.Value(member_name))


def get_enum_name(enum_name: str, value: int) -> str:
    """Return the string name of a protobuf enum value."""
    cls = globals().get(enum_name)
    if cls is None:
        raise KeyError(f"Unknown protobuf enum: {enum_name}")
    return cls.Name(value)


__all__ = [
    # Common
    "ProtoMessage",
    "ProtoHeartbeatEvent",
    # Auth
    "ProtoOAApplicationAuthReq",
    "ProtoOAApplicationAuthRes",
    "ProtoOAAccountAuthReq",
    "ProtoOAAccountAuthRes",
    "ProtoOAAccountLogoutReq",
    "ProtoOAGetAccountListByAccessTokenReq",
    "ProtoOARefreshTokenReq",
    "ProtoOAVersionReq",
    "ProtoOAVersionRes",
    # Trading
    "ProtoOANewOrderReq",
    "ProtoOACancelOrderReq",
    "ProtoOAAmendOrderReq",
    "ProtoOAAmendPositionSLTPReq",
    "ProtoOAClosePositionReq",
    "ProtoOADealListReq",
    "ProtoOADealListRes",
    "ProtoOAOrderListReq",
    "ProtoOAOrderListRes",
    "ProtoOAOrderDetailsReq",
    "ProtoOAOrderDetailsRes",
    # Reconcile
    "ProtoOAReconcileReq",
    "ProtoOAReconcileRes",
    # Market data
    "ProtoOASubscribeSpotsReq",
    "ProtoOAUnsubscribeSpotsReq",
    "ProtoOASubscribeLiveTrendbarReq",
    "ProtoOAUnsubscribeLiveTrendbarReq",
    "ProtoOASubscribeDepthQuotesReq",
    "ProtoOAUnsubscribeDepthQuotesReq",
    "ProtoOASymbolByIdReq",
    "ProtoOASymbolsListReq",
    "ProtoOAGetTrendbarsReq",
    "ProtoOAGetTickDataReq",
    # Events
    "ProtoOASpotEvent",
    "ProtoOADepthEvent",
    "ProtoOASymbolChangedEvent",
    "ProtoOAExecutionEvent",
    "ProtoOAOrderErrorEvent",
    "ProtoOATraderUpdatedEvent",
    "ProtoOAMarginChangedEvent",
    "ProtoOAAccountDisconnectEvent",
    "ProtoOAAccountsTokenInvalidatedEvent",
    "ProtoOAClientDisconnectEvent",
    "ProtoOATrailingSLChangedEvent",
    "ProtoOAErrorRes",
    # Trader
    "ProtoOATraderReq",
    "ProtoOATraderRes",
    "ProtoOAExpectedMarginReq",
    "ProtoOAGetPositionUnrealizedPnLReq",
    # Enums
    "ProtoOAOrderType",
    "ProtoOATradeSide",
    "ProtoOATimeInForce",
    "ProtoOAOrderStatus",
    "ProtoOAExecutionType",
    "ProtoOADealStatus",
    "ProtoOATrendbarPeriod",
    # Registry helpers
    "MESSAGE_REGISTRY",
    "get_message_class",
    "get_payload_type",
    "get_enum_value",
    "get_enum_name",
]
