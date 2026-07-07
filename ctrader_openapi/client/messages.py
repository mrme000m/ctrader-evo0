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
    ProtoOAAccountLogoutRes,
    ProtoOAAccountsTokenInvalidatedEvent,
    ProtoOAAmendOrderReq,
    ProtoOAAmendPositionSLTPReq,
    ProtoOAApplicationAuthReq,
    ProtoOAApplicationAuthRes,
    ProtoOAAssetClassListReq,
    ProtoOAAssetClassListRes,
    ProtoOAAssetListReq,
    ProtoOAAssetListRes,
    ProtoOACancelOrderReq,
    ProtoOACashFlowHistoryListReq,
    ProtoOACashFlowHistoryListRes,
    ProtoOAClientDisconnectEvent,
    ProtoOAClosePositionReq,
    ProtoOADealListByPositionIdReq,
    ProtoOADealListByPositionIdRes,
    ProtoOADealListReq,
    ProtoOADealListRes,
    ProtoOADealOffsetListReq,
    ProtoOADealOffsetListRes,
    ProtoOADepthEvent,
    ProtoOAErrorRes,
    ProtoOAExecutionEvent,
    ProtoOAExpectedMarginReq,
    ProtoOAExpectedMarginRes,
    ProtoOAGetAccountListByAccessTokenReq,
    ProtoOAGetAccountListByAccessTokenRes,
    ProtoOAGetCtidProfileByTokenReq,
    ProtoOAGetCtidProfileByTokenRes,
    ProtoOAGetDynamicLeverageByIDReq,
    ProtoOAGetDynamicLeverageByIDRes,
    ProtoOAGetPositionUnrealizedPnLReq,
    ProtoOAGetPositionUnrealizedPnLRes,
    ProtoOAGetTickDataReq,
    ProtoOAGetTickDataRes,
    ProtoOAGetTrendbarsReq,
    ProtoOAGetTrendbarsRes,
    ProtoOAMarginCallListReq,
    ProtoOAMarginCallListRes,
    ProtoOAMarginCallTriggerEvent,
    ProtoOAMarginCallUpdateEvent,
    ProtoOAMarginCallUpdateReq,
    ProtoOAMarginCallUpdateRes,
    ProtoOAMarginChangedEvent,
    ProtoOANewOrderReq,
    ProtoOAOrderDetailsReq,
    ProtoOAOrderDetailsRes,
    ProtoOAOrderErrorEvent,
    ProtoOAOrderListByPositionIdReq,
    ProtoOAOrderListByPositionIdRes,
    ProtoOAOrderListReq,
    ProtoOAOrderListRes,
    ProtoOAReconcileReq,
    ProtoOAReconcileRes,
    ProtoOARefreshTokenReq,
    ProtoOARefreshTokenRes,
    ProtoOASpotEvent,
    ProtoOASubscribeDepthQuotesReq,
    ProtoOASubscribeDepthQuotesRes,
    ProtoOASubscribeLiveTrendbarReq,
    ProtoOASubscribeLiveTrendbarRes,
    ProtoOASubscribeSpotsReq,
    ProtoOASubscribeSpotsRes,
    ProtoOASymbolByIdReq,
    ProtoOASymbolByIdRes,
    ProtoOASymbolCategoryListReq,
    ProtoOASymbolCategoryListRes,
    ProtoOASymbolChangedEvent,
    ProtoOASymbolsForConversionReq,
    ProtoOASymbolsForConversionRes,
    ProtoOASymbolsListReq,
    ProtoOASymbolsListRes,
    ProtoOATraderReq,
    ProtoOATraderRes,
    ProtoOATraderUpdatedEvent,
    ProtoOATrailingSLChangedEvent,
    ProtoOAUnsubscribeDepthQuotesReq,
    ProtoOAUnsubscribeDepthQuotesRes,
    ProtoOAUnsubscribeLiveTrendbarReq,
    ProtoOAUnsubscribeLiveTrendbarRes,
    ProtoOAUnsubscribeSpotsReq,
    ProtoOAUnsubscribeSpotsRes,
    ProtoOAVersionReq,
    ProtoOAVersionRes,
)

# ── Model-level enums and data classes ───────────────────────────────────────
from ctrader_open_api.messages.OpenApiModelMessages_pb2 import (
    ProtoOAAccessRights,
    ProtoOAAccountType,
    ProtoOAArchivedSymbol,
    ProtoOAAsset,
    ProtoOAAssetClass,
    ProtoOABonusDepositWithdraw,
    ProtoOAChangeBalanceType,
    ProtoOAChangeBonusType,
    ProtoOAClientPermissionScope,
    ProtoOAClosePositionDetail,
    ProtoOACommissionType,
    ProtoOACtidProfile,
    ProtoOACtidTraderAccount,
    ProtoOADayOfWeek,
    ProtoOADeal,
    ProtoOADealOffset,
    ProtoOADealStatus,
    ProtoOADepositWithdraw,
    ProtoOADepthQuote,
    ProtoOADynamicLeverage,
    ProtoOADynamicLeverageTier,
    ProtoOAErrorCode,
    ProtoOAExecutionType,
    ProtoOAExpectedMargin,
    ProtoOAHoliday,
    ProtoOAInterval,
    ProtoOALightSymbol,
    ProtoOALimitedRiskMarginCalculationStrategy,
    ProtoOAMarginCall,
    ProtoOAMinCommissionType,
    ProtoOANotificationType,
    ProtoOAOrder,
    ProtoOAOrderStatus,
    ProtoOAOrderTriggerMethod,
    ProtoOAOrderType,
    ProtoOAPayloadType,
    ProtoOAPosition,
    ProtoOAPositionStatus,
    ProtoOAPositionUnrealizedPnL,
    ProtoOAQuoteType,
    ProtoOASwapCalculationType,
    ProtoOASymbol,
    ProtoOASymbolCategory,
    ProtoOASymbolDistanceType,
    ProtoOATickData,
    ProtoOATimeInForce,
    ProtoOATotalMarginCalculationType,
    ProtoOATradeData,
    ProtoOATradeSide,
    ProtoOATrader,
    ProtoOATradingMode,
    ProtoOATrendbar,
    ProtoOATrendbarPeriod,
)

# ── Payload-type → class registry ────────────────────────────────────────────

_EVENT_CLASSES: list[type] = [
    ProtoHeartbeatEvent,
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
    ProtoOAMarginCallTriggerEvent,
    ProtoOAMarginCallUpdateEvent,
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
    "ProtoOAAccountLogoutRes",
    "ProtoOAGetAccountListByAccessTokenReq",
    "ProtoOAGetAccountListByAccessTokenRes",
    "ProtoOARefreshTokenReq",
    "ProtoOARefreshTokenRes",
    "ProtoOAVersionReq",
    "ProtoOAVersionRes",
    "ProtoOAGetCtidProfileByTokenReq",
    "ProtoOAGetCtidProfileByTokenRes",
    # Trading
    "ProtoOANewOrderReq",
    "ProtoOACancelOrderReq",
    "ProtoOAAmendOrderReq",
    "ProtoOAAmendPositionSLTPReq",
    "ProtoOAClosePositionReq",
    "ProtoOADealListReq",
    "ProtoOADealListRes",
    "ProtoOADealListByPositionIdReq",
    "ProtoOADealListByPositionIdRes",
    "ProtoOADealOffsetListReq",
    "ProtoOADealOffsetListRes",
    "ProtoOAOrderListReq",
    "ProtoOAOrderListRes",
    "ProtoOAOrderListByPositionIdReq",
    "ProtoOAOrderListByPositionIdRes",
    "ProtoOAOrderDetailsReq",
    "ProtoOAOrderDetailsRes",
    "ProtoOAExpectedMarginReq",
    "ProtoOAExpectedMarginRes",
    "ProtoOAGetPositionUnrealizedPnLReq",
    "ProtoOAGetPositionUnrealizedPnLRes",
    "ProtoOACashFlowHistoryListReq",
    "ProtoOACashFlowHistoryListRes",
    "ProtoOAMarginCallListReq",
    "ProtoOAMarginCallListRes",
    "ProtoOAMarginCallUpdateReq",
    "ProtoOAMarginCallUpdateRes",
    "ProtoOAGetDynamicLeverageByIDReq",
    "ProtoOAGetDynamicLeverageByIDRes",
    # Reconcile
    "ProtoOAReconcileReq",
    "ProtoOAReconcileRes",
    # Market data
    "ProtoOASubscribeSpotsReq",
    "ProtoOASubscribeSpotsRes",
    "ProtoOAUnsubscribeSpotsReq",
    "ProtoOAUnsubscribeSpotsRes",
    "ProtoOASubscribeLiveTrendbarReq",
    "ProtoOASubscribeLiveTrendbarRes",
    "ProtoOAUnsubscribeLiveTrendbarReq",
    "ProtoOAUnsubscribeLiveTrendbarRes",
    "ProtoOASubscribeDepthQuotesReq",
    "ProtoOASubscribeDepthQuotesRes",
    "ProtoOAUnsubscribeDepthQuotesReq",
    "ProtoOAUnsubscribeDepthQuotesRes",
    "ProtoOASymbolByIdReq",
    "ProtoOASymbolByIdRes",
    "ProtoOASymbolsListReq",
    "ProtoOASymbolsListRes",
    "ProtoOASymbolCategoryListReq",
    "ProtoOASymbolCategoryListRes",
    "ProtoOASymbolsForConversionReq",
    "ProtoOASymbolsForConversionRes",
    "ProtoOAAssetListReq",
    "ProtoOAAssetListRes",
    "ProtoOAAssetClassListReq",
    "ProtoOAAssetClassListRes",
    "ProtoOAGetTickDataReq",
    "ProtoOAGetTickDataRes",
    "ProtoOAGetTrendbarsReq",
    "ProtoOAGetTrendbarsRes",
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
    "ProtoOAMarginCallTriggerEvent",
    "ProtoOAMarginCallUpdateEvent",
    "ProtoOAErrorRes",
    # Trader
    "ProtoOATraderReq",
    "ProtoOATraderRes",
    # Models
    "ProtoOAAccessRights",
    "ProtoOAAccountType",
    "ProtoOAArchivedSymbol",
    "ProtoOAAsset",
    "ProtoOAAssetClass",
    "ProtoOABonusDepositWithdraw",
    "ProtoOAChangeBalanceType",
    "ProtoOAChangeBonusType",
    "ProtoOAClientPermissionScope",
    "ProtoOAClosePositionDetail",
    "ProtoOACommissionType",
    "ProtoOACtidProfile",
    "ProtoOACtidTraderAccount",
    "ProtoOADayOfWeek",
    "ProtoOADeal",
    "ProtoOADealOffset",
    "ProtoOADealStatus",
    "ProtoOADepositWithdraw",
    "ProtoOADepthQuote",
    "ProtoOADynamicLeverage",
    "ProtoOADynamicLeverageTier",
    "ProtoOAErrorCode",
    "ProtoOAExecutionType",
    "ProtoOAExpectedMargin",
    "ProtoOAHoliday",
    "ProtoOAInterval",
    "ProtoOALightSymbol",
    "ProtoOALimitedRiskMarginCalculationStrategy",
    "ProtoOAMarginCall",
    "ProtoOAMinCommissionType",
    "ProtoOANotificationType",
    "ProtoOAOrder",
    "ProtoOAOrderStatus",
    "ProtoOAOrderTriggerMethod",
    "ProtoOAOrderType",
    "ProtoOAPayloadType",
    "ProtoOAPosition",
    "ProtoOAPositionStatus",
    "ProtoOAPositionUnrealizedPnL",
    "ProtoOAQuoteType",
    "ProtoOASwapCalculationType",
    "ProtoOASymbol",
    "ProtoOASymbolCategory",
    "ProtoOASymbolDistanceType",
    "ProtoOATickData",
    "ProtoOATimeInForce",
    "ProtoOATotalMarginCalculationType",
    "ProtoOATradeData",
    "ProtoOATradeSide",
    "ProtoOATrader",
    "ProtoOATradingMode",
    "ProtoOATrendbar",
    "ProtoOATrendbarPeriod",
    # Enums (re-export for convenience)
    "ProtoOADealStatus",
    "ProtoOAExecutionType",
    "ProtoOAOrderStatus",
    "ProtoOAOrderType",
    "ProtoOATimeInForce",
    "ProtoOATradeSide",
    "ProtoOATrendbarPeriod",
    # Registry helpers
    "MESSAGE_REGISTRY",
    "get_message_class",
    "get_payload_type",
    "get_enum_value",
    "get_enum_name",
]
