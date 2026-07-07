"""Integration tests for the TradingAccount convenience layer.

These tests exercise every public order-placement method on
:class:`~ctrader_openapi.convenience.TradingAccount` against a **live**
demo cTrader account.  Orders use the minimum valid lot size and are
immediately cancelled / closed to minimise account impact.

Run with::

    pytest tests/test_integration_convenience.py -v -m integration
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from ctrader_openapi.convenience.account import TradingAccount

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# ── Constants ──────────────────────────────────────────────────────────────

_SPOT_SUBSCRIBE_TIMEOUT = 15.0
_EURUSD_SYMBOL_ID = 1

# ── Helpers (mirrored from test_integration_orders.py) ─────────────────────


def _order_id_from_submit(result: Any) -> int | None:
    """Extract orderId from a submit() result.

    The server may return either ``ProtoOANewOrderRes`` (top-level
    ``orderId``) or ``ProtoOAExecutionEvent`` (nested inside
    ``result.order.orderId``).
    """
    if result is None:
        return None
    # Direct ProtoOANewOrderRes
    oid = getattr(result, "orderId", None)
    if oid:
        return oid
    # Nested inside ProtoOAExecutionEvent.order
    order = getattr(result, "order", None)
    if order:
        return getattr(order, "orderId", None)
    return None


async def _wait_for_tick(hub, account_id: int, symbol_id: int) -> Any:
    tick = hub.demo.market_data.get_last_tick(symbol_id)
    if tick is not None:
        return tick
    await hub.subscribe_spots(account_id, [symbol_id], is_live=False)
    deadline = time.time() + _SPOT_SUBSCRIBE_TIMEOUT
    while time.time() < deadline:
        tick = hub.demo.market_data.get_last_tick(symbol_id)
        if tick is not None:
            return tick
        await asyncio.sleep(0.25)
    return None


async def _get_active_symbol(hub, account_id: int) -> int:
    await hub.demo.market_data.load_symbols(account_id)
    sym_id = _EURUSD_SYMBOL_ID
    if sym_id not in hub.demo.market_data._symbols:
        pytest.skip("EURUSD (symbolId=1) not available on this account")
    return sym_id


def _compute_min_volume_lots(symbol_info) -> float:
    lot_size = symbol_info.lot_size or 100_000
    min_volume_units = symbol_info.min_volume or 1_000
    step_volume_units = symbol_info.step_volume or 1_000
    min_lots = min_volume_units / lot_size
    step_lots = step_volume_units / lot_size
    lots = max(step_lots, round(min_lots / step_lots) * step_lots)
    return lots


def _calc_sl_tp(tick, side: str, digits: int) -> tuple[float, float]:
    pip = 10 ** (-digits)
    sl_pips = 50 * pip
    tp_pips = 100 * pip
    if side.upper() == "BUY":
        sl = round(tick.bid - sl_pips, digits)
        tp = round(tick.bid + tp_pips, digits)
    else:
        sl = round(tick.ask + sl_pips, digits)
        tp = round(tick.ask - tp_pips, digits)
    return sl, tp


def _calc_limit_price(tick, side: str, digits: int) -> float:
    margin = 0.0100
    if side.upper() == "BUY":
        return round(tick.bid - margin, digits)
    return round(tick.ask + margin, digits)


def _calc_stop_price(tick, side: str, digits: int) -> float:
    margin = 0.0100
    if side.upper() == "BUY":
        return round(tick.ask + margin, digits)
    return round(tick.bid - margin, digits)


def _calc_stop_limit_prices(tick, side: str, digits: int) -> tuple[float, float]:
    limit_offset = 0.0050
    if side.upper() == "BUY":
        stop_price = round(tick.ask + 0.0100, digits)
        limit_price = round(stop_price + limit_offset, digits)
    else:
        stop_price = round(tick.bid - 0.0100, digits)
        limit_price = round(stop_price - limit_offset, digits)
    return stop_price, limit_price


async def _cancel_all_pending_orders(hub, account_id: int, symbol_id: int) -> None:
    now_ms = int(time.time() * 1000)
    from_ts = now_ms - 24 * 60 * 60 * 1000
    res = await hub.demo.protocol.send_request(
        "ProtoOAOrderListReq",
        ctidTraderAccountId=account_id,
        fromTimestamp=from_ts,
        toTimestamp=now_ms,
    )
    for order in getattr(res, "order", []):
        td = getattr(order, "tradeData", None)
        if getattr(td, "symbolId", None) != symbol_id:
            continue
        oid = getattr(order, "orderId", None)
        if oid is not None:
            try:
                await hub.demo.execution.cancel(account_id, oid)
            except Exception:
                pass


async def _close_all_positions_for_symbol(
    hub, account_id: int, symbol_id: int
) -> None:
    rec = await hub.demo.protocol.reconcile(account_id)
    for pos in getattr(rec, "position", []):
        td = getattr(pos, "tradeData", None)
        if td and getattr(td, "symbolId", None) == symbol_id:
            pos_id = getattr(pos, "positionId", None)
            if pos_id is None:
                continue
            # Prefer letting execution.close_position auto-compute volume
            # so we don't risk TRADING_BAD_VOLUME from a manual calc.
            try:
                await hub.demo.execution.close_position(
                    account_id, pos_id, symbol_id, volume_lots=None
                )
                print(f"  Closed position {pos_id}")
            except Exception as exc:
                print(f"  Failed to close position {pos_id}: {exc}")


async def _find_position(hub, account_id: int, symbol_id: int) -> Any:
    rec = await hub.demo.protocol.reconcile(account_id)
    for pos in getattr(rec, "position", []):
        td = getattr(pos, "tradeData", None)
        if td and getattr(td, "symbolId", None) == symbol_id:
            return pos
    return None


async def _find_pending_order(
    hub, account_id: int, symbol_id: int, client_order_id: str | None = None
) -> Any:
    now_ms = int(time.time() * 1000)
    from_ts = now_ms - 24 * 60 * 60 * 1000
    res = await hub.demo.protocol.send_request(
        "ProtoOAOrderListReq",
        ctidTraderAccountId=account_id,
        fromTimestamp=from_ts,
        toTimestamp=now_ms,
    )
    for order in getattr(res, "order", []):
        td = getattr(order, "tradeData", None)
        if td and getattr(td, "symbolId", None) == symbol_id:
            if client_order_id is None:
                return order
            if getattr(order, "clientOrderId", None) == client_order_id:
                return order
    return None


# ── Fixture ────────────────────────────────────────────────────────────────


@pytest.fixture
async def trading_account(hub, demo_account_id):
    """Return a TradingAccount wrapper around the shared demo hub."""
    acct = TradingAccount(hub, demo_account_id, is_live=False)
    return acct


# ── Symbol resolution ──────────────────────────────────────────────────────


class TestSymbolResolution:
    async def test_resolve_symbol_by_name(self, trading_account, hub, demo_account_id):
        await hub.demo.market_data.load_symbols(demo_account_id)
        sym_id = trading_account.resolve_symbol("EURUSD")
        assert isinstance(sym_id, int)
        assert sym_id > 0
        print(f"Resolved EURUSD -> {sym_id}")

    async def test_resolve_symbol_by_int(self, trading_account):
        assert trading_account.resolve_symbol(1) == 1

    async def test_resolve_or_none_found(self, trading_account, hub, demo_account_id):
        await hub.demo.market_data.load_symbols(demo_account_id)
        sym_id = trading_account._resolve_or_none("EURUSD")
        assert sym_id is not None
        assert isinstance(sym_id, int)

    async def test_resolve_or_none_not_found(self, trading_account):
        sym_id = trading_account._resolve_or_none("NONEXISTENTPAIR999")
        assert sym_id is None


# ── Market orders ──────────────────────────────────────────────────────────


class TestMarketOrders:
    async def test_market_buy_with_label_comment_client_order_id(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        sl, tp = _calc_sl_tp(tick, "BUY", info.digits)
        client_order_id = f"conv_mkt_buy_{int(time.time())}"

        result = await trading_account.market_buy(
            "EURUSD",
            lots,
            sl=sl,
            tp=tp,
            label="conv_test",
            comment="Convenience market buy",
            client_order_id=client_order_id,
        )
        assert result is not None
        print(f"market_buy result: {type(result).__name__}")

        pos = await _find_position(hub, demo_account_id, sym_id)
        assert pos is not None
        pos_id = getattr(pos, "positionId", None)
        await hub.demo.execution.close_position(
            demo_account_id, pos_id, sym_id, volume_lots=lots
        )
        print("Position closed")

    async def test_market_sell_with_sl_pips_tp_pips(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))

        result = await trading_account.market_sell(
            "EURUSD", lots, sl_pips=50, tp_pips=100
        )
        assert result is not None
        print(f"market_sell result: {type(result).__name__}")

        pos = await _find_position(hub, demo_account_id, sym_id)
        assert pos is not None
        pos_id = getattr(pos, "positionId", None)
        await hub.demo.execution.close_position(
            demo_account_id, pos_id, sym_id, volume_lots=lots
        )
        print("Position closed")


# ── Market Range orders ────────────────────────────────────────────────────


class TestMarketRangeOrders:
    async def test_market_range_buy(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))

        try:
            result = await trading_account.market_range_buy(
                "EURUSD", lots, max_slippage_pips=10
            )
        except Exception as exc:
            if "not supported" in str(exc).lower() or "not allowed" in str(exc).lower():
                pytest.skip(f"MARKET_RANGE not supported by broker: {exc}")
            raise

        assert result is not None
        print(f"market_range_buy result: {type(result).__name__}")

        pos = await _find_position(hub, demo_account_id, sym_id)
        if pos is not None:
            pos_id = getattr(pos, "positionId", None)
            await hub.demo.execution.close_position(
                demo_account_id, pos_id, sym_id, volume_lots=lots
            )
            print("Position closed")

    async def test_market_range_sell_with_base_slippage(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))

        base_price = round(tick.bid - 0.0100, info.digits)
        try:
            result = await trading_account.market_range_sell(
                "EURUSD", lots, base_slippage_price=base_price
            )
        except Exception as exc:
            if "not supported" in str(exc).lower() or "not allowed" in str(exc).lower():
                pytest.skip(f"MARKET_RANGE not supported by broker: {exc}")
            raise

        assert result is not None
        print(f"market_range_sell result: {type(result).__name__}")

        pos = await _find_position(hub, demo_account_id, sym_id)
        if pos is not None:
            pos_id = getattr(pos, "positionId", None)
            await hub.demo.execution.close_position(
                demo_account_id, pos_id, sym_id, volume_lots=lots
            )
            print("Position closed")


# ── Limit orders ───────────────────────────────────────────────────────────


class TestLimitOrders:
    async def test_limit_buy(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        limit_price = _calc_limit_price(tick, "BUY", info.digits)
        client_order_id = f"conv_lim_buy_{int(time.time())}"

        result = await trading_account.limit_buy(
            "EURUSD",
            lots,
            price=limit_price,
            sl=round(limit_price - 0.0050, info.digits),
            tp=round(limit_price + 0.0100, info.digits),
            label="conv_limit_buy",
            comment="Convenience limit buy",
            client_order_id=client_order_id,
        )
        assert result is not None
        order_id = _order_id_from_submit(result)
        assert order_id is not None, (
            f"LIMIT BUY rejected or no orderId; result type={type(result).__name__}"
        )
        print(f"limit_buy order_id={order_id}")

        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None
        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")

    async def test_limit_sell(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        limit_price = _calc_limit_price(tick, "SELL", info.digits)
        client_order_id = f"conv_lim_sell_{int(time.time())}"

        result = await trading_account.limit_sell(
            "EURUSD",
            lots,
            price=limit_price,
            label="conv_limit_sell",
            client_order_id=client_order_id,
        )
        assert result is not None
        order_id = _order_id_from_submit(result)
        assert order_id is not None, (
            f"LIMIT SELL rejected or no orderId; result type={type(result).__name__}"
        )
        print(f"limit_sell order_id={order_id}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")


# ── Stop orders ────────────────────────────────────────────────────────────


class TestStopOrders:
    async def test_stop_buy(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price = _calc_stop_price(tick, "BUY", info.digits)
        client_order_id = f"conv_stop_buy_{int(time.time())}"

        result = await trading_account.stop_buy(
            "EURUSD",
            lots,
            price=stop_price,
            label="conv_stop_buy",
            client_order_id=client_order_id,
        )
        assert result is not None
        order_id = _order_id_from_submit(result)
        assert order_id is not None, (
            f"STOP BUY rejected or no orderId; result type={type(result).__name__}"
        )
        print(f"stop_buy order_id={order_id}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")

    async def test_stop_sell(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price = _calc_stop_price(tick, "SELL", info.digits)
        client_order_id = f"conv_stop_sell_{int(time.time())}"

        result = await trading_account.stop_sell(
            "EURUSD",
            lots,
            price=stop_price,
            comment="Convenience stop sell",
            client_order_id=client_order_id,
        )
        assert result is not None
        order_id = _order_id_from_submit(result)
        assert order_id is not None, (
            f"STOP SELL rejected or no orderId; result type={type(result).__name__}"
        )
        print(f"stop_sell order_id={order_id}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")


# ── Stop-Limit orders ──────────────────────────────────────────────────────


class TestStopLimitOrders:
    async def test_stop_limit_buy_with_max_slippage(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price, limit_price = _calc_stop_limit_prices(tick, "BUY", info.digits)
        client_order_id = f"conv_stpl_buy_{int(time.time())}"

        result = await trading_account.stop_limit_buy(
            "EURUSD",
            lots,
            stop_price=stop_price,
            limit_price=limit_price,
            max_slippage_pips=5,
            label="conv_stp_lim_buy",
            client_order_id=client_order_id,
        )
        assert result is not None
        order_id = _order_id_from_submit(result)
        if order_id is None and hasattr(result, "errorCode"):
            err_code = getattr(result, "errorCode", "UNKNOWN")
            desc = getattr(result, "description", "")
            pytest.skip(f"STOP_LIMIT BUY not accepted: {err_code} – {desc}")
        assert order_id is not None, (
            f"STOP_LIMIT BUY rejected or no orderId; result type={type(result).__name__}"
        )
        print(f"stop_limit_buy order_id={order_id}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")

    async def test_stop_limit_sell_with_max_slippage(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price, limit_price = _calc_stop_limit_prices(tick, "SELL", info.digits)
        client_order_id = f"conv_stpl_sell_{int(time.time())}"

        result = await trading_account.stop_limit_sell(
            "EURUSD",
            lots,
            stop_price=stop_price,
            limit_price=limit_price,
            max_slippage_pips=5,
            label="conv_stp_lim_sell",
            comment="Convenience stop-limit sell",
            client_order_id=client_order_id,
        )
        assert result is not None
        order_id = _order_id_from_submit(result)
        if order_id is None and hasattr(result, "errorCode"):
            err_code = getattr(result, "errorCode", "UNKNOWN")
            desc = getattr(result, "description", "")
            pytest.skip(f"STOP_LIMIT SELL not accepted: {err_code} – {desc}")
        assert order_id is not None, (
            f"STOP_LIMIT SELL rejected or no orderId; result type={type(result).__name__}"
        )
        print(f"stop_limit_sell order_id={order_id}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")


# ── OCO bracket ────────────────────────────────────────────────────────────


class TestOcoBracket:
    async def test_oco_bracket_buy_with_metadata(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        entry = round(tick.bid, info.digits)
        stop_price = _calc_stop_price(tick, "SELL", info.digits)
        limit_price = _calc_limit_price(tick, "SELL", info.digits)
        client_order_id = f"conv_oco_{int(time.time())}"

        result = await trading_account.oco_bracket(
            "EURUSD",
            entry_price=entry,
            stop_price=stop_price,
            limit_price=limit_price,
            lots=lots,
            side="BUY",
            label="conv_oco",
            comment="Convenience OCO",
            client_order_id=client_order_id,
        )
        assert "stop" in result
        assert "limit" in result

        stop_order_id = _order_id_from_submit(result["stop"])
        limit_order_id = _order_id_from_submit(result["limit"])
        assert stop_order_id is not None, (
            f"OCO stop rejected or no orderId; result type={type(result['stop']).__name__}"
        )
        assert limit_order_id is not None, (
            f"OCO limit rejected or no orderId; result type={type(result['limit']).__name__}"
        )
        print(f"OCO BUY stop={stop_order_id}, limit={limit_order_id}")

        # Cancel both
        await hub.demo.execution.cancel(demo_account_id, stop_order_id)
        await hub.demo.execution.cancel(demo_account_id, limit_order_id)
        print("Both OCO orders cancelled")

    async def test_oco_bracket_sell_side(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        entry = round(tick.ask, info.digits)
        stop_price = _calc_stop_price(tick, "BUY", info.digits)
        limit_price = _calc_limit_price(tick, "BUY", info.digits)

        result = await trading_account.oco_bracket(
            "EURUSD",
            entry_price=entry,
            stop_price=stop_price,
            limit_price=limit_price,
            lots=lots,
            side="SELL",
        )
        assert "stop" in result
        assert "limit" in result

        stop_order_id = _order_id_from_submit(result["stop"])
        limit_order_id = _order_id_from_submit(result["limit"])
        assert stop_order_id is not None
        assert limit_order_id is not None
        print(f"OCO SELL stop={stop_order_id}, limit={limit_order_id}")

        await hub.demo.execution.cancel(demo_account_id, stop_order_id)
        await hub.demo.execution.cancel(demo_account_id, limit_order_id)
        print("Both OCO orders cancelled")


# ── Attach SL/TP ───────────────────────────────────────────────────────────


class TestAttachSlTp:
    async def test_attach_sltp_with_trailing_sl(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))

        # Open a position first
        result = await trading_account.market_buy("EURUSD", lots)
        assert result is not None

        pos = await _find_position(hub, demo_account_id, sym_id)
        if pos is None:
            pytest.skip("Position not found after market buy")
        pos_id = getattr(pos, "positionId", None)

        sl, tp = _calc_sl_tp(tick, "BUY", info.digits)
        amend = await trading_account.attach_sltp(
            position_id=pos_id,
            sl=sl,
            tp=tp,
            trailing_sl=True,
        )
        assert amend is not None
        print(f"attach_sltp trailing result: {type(amend).__name__}")

        # Clean up
        await hub.demo.execution.close_position(
            demo_account_id, pos_id, sym_id, volume_lots=lots
        )
        print("Position closed")


# ── Position management ────────────────────────────────────────────────────


class TestPositionManagement:
    async def test_close_position_with_volume_lots(
        self, trading_account, hub, demo_account_id
    ):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        step_lots = (info.step_volume or 1_000) / (info.lot_size or 100_000)
        min_lots = max(0.01, _compute_min_volume_lots(info))
        open_lots = min_lots + step_lots
        close_lots = min_lots

        # Open position with enough volume for partial close
        result = await trading_account.market_buy("EURUSD", open_lots)
        assert result is not None

        pos = await _find_position(hub, demo_account_id, sym_id)
        if pos is None:
            pytest.skip("Position not found after market buy")
        pos_id = getattr(pos, "positionId", None)
        td = getattr(pos, "tradeData", None)
        raw_vol = getattr(td, "volume", 0)
        lot_size = getattr(td, "lotSize", 100_000) or 100_000

        # Partial close via convenience layer
        close_res = await trading_account.close_position(
            position_id=pos_id,
            symbol="EURUSD",
            volume_lots=close_lots,
        )
        assert close_res is not None
        print(f"Partial close result: {type(close_res).__name__}")

        # Verify remaining volume or full close
        rec = await hub.demo.protocol.reconcile(demo_account_id)
        remaining = [
            p
            for p in getattr(rec, "position", [])
            if getattr(getattr(p, "tradeData", None), "symbolId", None) == sym_id
        ]
        if remaining:
            rem_vol = getattr(getattr(remaining[0], "tradeData", None), "volume", 0)
            rem_lots = rem_vol / lot_size
            print(f"Remaining lots after partial close: {rem_lots}")
            # Close the rest
            rem_pos_id = getattr(remaining[0], "positionId", None)
            await hub.demo.execution.close_position(
                demo_account_id, rem_pos_id, sym_id, volume_lots=rem_lots
            )
        else:
            print("Position fully closed by partial close")

    async def test_cancel_order(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        limit_price = _calc_limit_price(tick, "BUY", info.digits)

        # Place a limit order so we can cancel it
        result = await trading_account.limit_buy("EURUSD", lots, price=limit_price)
        order_id = _order_id_from_submit(result)
        assert order_id is not None, (
            f"LIMIT BUY rejected or no orderId; result type={type(result).__name__}"
        )

        cancel_res = await trading_account.cancel_order(order_id)
        assert cancel_res is not None
        print(f"cancel_order result: {type(cancel_res).__name__}")


# ── Cleanup guard ──────────────────────────────────────────────────────────


class TestCleanupGuard:
    async def test_account_is_flat_at_start(self, trading_account, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        # Run cleanup twice to handle any races or close failures from prior tests.
        for _ in range(2):
            await _cancel_all_pending_orders(hub, demo_account_id, sym_id)
            await _close_all_positions_for_symbol(hub, demo_account_id, sym_id)
            await asyncio.sleep(0.5)

        rec = await hub.demo.protocol.reconcile(demo_account_id)
        leaked_positions = [
            p for p in getattr(rec, "position", [])
            if getattr(getattr(p, "tradeData", None), "symbolId", None) == sym_id
        ]
        leaked_orders = [
            o for o in getattr(rec, "order", [])
            if getattr(getattr(o, "tradeData", None), "symbolId", None) == sym_id
        ]
        if leaked_positions or leaked_orders:
            pytest.fail(
                f"Account not flat for EURUSD: "
                f"{len(leaked_positions)} positions, {len(leaked_orders)} orders"
            )
        print("Account is flat for EURUSD")
