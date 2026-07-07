"""Test centralized message imports and registry."""

from __future__ import annotations

import pytest

from ctrader_openapi.client import messages


class TestMessageRegistry:
    """Ensure every event class resolves in the MESSAGE_REGISTRY."""

    def test_all_event_classes_in_registry(self):
        event_classes = [
            messages.ProtoOASpotEvent,
            messages.ProtoOADepthEvent,
            messages.ProtoOASymbolChangedEvent,
            messages.ProtoOAExecutionEvent,
            messages.ProtoOAOrderErrorEvent,
            messages.ProtoOATraderUpdatedEvent,
            messages.ProtoOAMarginChangedEvent,
            messages.ProtoOAAccountDisconnectEvent,
            messages.ProtoOAAccountsTokenInvalidatedEvent,
            messages.ProtoOAClientDisconnectEvent,
            messages.ProtoOATrailingSLChangedEvent,
            messages.ProtoOAMarginCallTriggerEvent,
            messages.ProtoOAMarginCallUpdateEvent,
            messages.ProtoHeartbeatEvent,
            messages.ProtoOAErrorRes,
        ]
        for cls in event_classes:
            pt = cls().payloadType
            assert pt in messages.MESSAGE_REGISTRY, f"{cls.__name__} missing"
            assert messages.MESSAGE_REGISTRY[pt] is cls

    def test_get_message_class_happy_path(self):
        pt = messages.ProtoOASpotEvent().payloadType
        assert messages.get_message_class(pt) is messages.ProtoOASpotEvent

    def test_get_message_class_missing(self):
        assert messages.get_message_class(-1) is None

    def test_get_payload_type(self):
        pt = messages.get_payload_type("ProtoOASpotEvent")
        assert pt == messages.ProtoOASpotEvent().payloadType

    def test_get_payload_type_unknown(self):
        with pytest.raises(KeyError):
            messages.get_payload_type("ProtoOANonExistent")


class TestEnumHelpers:
    def test_enum_value_round_trip(self):
        val = messages.get_enum_value("ProtoOAOrderType", "MARKET")
        assert messages.get_enum_name("ProtoOAOrderType", val) == "MARKET"

    def test_enum_value_unknown_member(self):
        with pytest.raises(ValueError):
            messages.get_enum_value("ProtoOAOrderType", "FAKE")

    def test_enum_name_invalid(self):
        with pytest.raises(ValueError):
            messages.get_enum_name("ProtoOAOrderType", 999_999)


class TestModelImports:
    """Verify that model/data classes are importable."""

    def test_all_models_importable(self):
        names = [
            "ProtoOADeal",
            "ProtoOAOrder",
            "ProtoOAPosition",
            "ProtoOASymbol",
            "ProtoOATrader",
            "ProtoOADepthQuote",
            "ProtoOATrendbar",
            "ProtoOAExpectedMargin",
            "ProtoOAMarginCall",
            "ProtoOACtidProfile",
        ]
        for name in names:
            cls = getattr(messages, name, None)
            assert cls is not None, f"{name} not exposed"


class TestRequestResponsePairs:
    """Every request should have a matching response (best-effort)."""

    def test_pairs(self):
        pairs = [
            ("ProtoOAAccountAuthReq", "ProtoOAAccountAuthRes"),
            ("ProtoOAAccountLogoutReq", "ProtoOAAccountLogoutRes"),
            ("ProtoOAApplicationAuthReq", "ProtoOAApplicationAuthRes"),
            ("ProtoOAAssetClassListReq", "ProtoOAAssetClassListRes"),
            ("ProtoOAAssetListReq", "ProtoOAAssetListRes"),
            ("ProtoOACashFlowHistoryListReq", "ProtoOACashFlowHistoryListRes"),
            ("ProtoOADealListByPositionIdReq", "ProtoOADealListByPositionIdRes"),
            ("ProtoOADealListReq", "ProtoOADealListRes"),
            ("ProtoOADealOffsetListReq", "ProtoOADealOffsetListRes"),
            ("ProtoOAExpectedMarginReq", "ProtoOAExpectedMarginRes"),
            ("ProtoOAGetAccountListByAccessTokenReq", "ProtoOAGetAccountListByAccessTokenRes"),
            ("ProtoOAGetCtidProfileByTokenReq", "ProtoOAGetCtidProfileByTokenRes"),
            ("ProtoOAGetDynamicLeverageByIDReq", "ProtoOAGetDynamicLeverageByIDRes"),
            ("ProtoOAGetPositionUnrealizedPnLReq", "ProtoOAGetPositionUnrealizedPnLRes"),
            ("ProtoOAGetTickDataReq", "ProtoOAGetTickDataRes"),
            ("ProtoOAGetTrendbarsReq", "ProtoOAGetTrendbarsRes"),
            ("ProtoOAMarginCallListReq", "ProtoOAMarginCallListRes"),
            ("ProtoOAMarginCallUpdateReq", "ProtoOAMarginCallUpdateRes"),
            ("ProtoOAOrderDetailsReq", "ProtoOAOrderDetailsRes"),
            ("ProtoOAOrderListByPositionIdReq", "ProtoOAOrderListByPositionIdRes"),
            ("ProtoOAOrderListReq", "ProtoOAOrderListRes"),
            ("ProtoOAReconcileReq", "ProtoOAReconcileRes"),
            ("ProtoOARefreshTokenReq", "ProtoOARefreshTokenRes"),
            ("ProtoOASubscribeDepthQuotesReq", "ProtoOASubscribeDepthQuotesRes"),
            ("ProtoOASubscribeLiveTrendbarReq", "ProtoOASubscribeLiveTrendbarRes"),
            ("ProtoOASubscribeSpotsReq", "ProtoOASubscribeSpotsRes"),
            ("ProtoOASymbolByIdReq", "ProtoOASymbolByIdRes"),
            ("ProtoOASymbolCategoryListReq", "ProtoOASymbolCategoryListRes"),
            ("ProtoOASymbolsForConversionReq", "ProtoOASymbolsForConversionRes"),
            ("ProtoOASymbolsListReq", "ProtoOASymbolsListRes"),
            ("ProtoOATraderReq", "ProtoOATraderRes"),
            ("ProtoOAUnsubscribeDepthQuotesReq", "ProtoOAUnsubscribeDepthQuotesRes"),
            ("ProtoOAUnsubscribeLiveTrendbarReq", "ProtoOAUnsubscribeLiveTrendbarRes"),
            ("ProtoOAUnsubscribeSpotsReq", "ProtoOAUnsubscribeSpotsRes"),
            ("ProtoOAVersionReq", "ProtoOAVersionRes"),
        ]
        for req_name, res_name in pairs:
            req = getattr(messages, req_name, None)
            res = getattr(messages, res_name, None)
            assert req is not None, f"{req_name} missing"
            assert res is not None, f"{res_name} missing"
