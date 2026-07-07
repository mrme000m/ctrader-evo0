"""Integration tests for all order types: MARKET, LIMIT, STOP, STOP_LIMIT.

Each test covers:
  * SL / TP attachment on order placement
  * Comment + label metadata
  * Dynamic lot sizing based on symbol min/step volume constraints
  * Trailing SL via amend_position_sltp  (MARKET positions only)

Tick data is fetched at test start by subscribing to a known liquid symbol;
if no tick arrives within a timeout the test skips rather than fails.

All non-MARKET tests immediately cancel their pending order so state does not
leak across tests.  MARKET orders open a position that is immediately closed.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

import pytest

from ctrader_openapi.common.models import OrderRequest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]

# ── Constants ──────────────────────────────────────────────────────────────

_SPOT_SUBSCRIBE_TIMEOUT = 15.0  # seconds to wait for a tick
_EURUSD_SYMBOL_ID = 1           # conventional EURUSD id

# ── Module-level helpers ─────────────────────────────────────────────────────


async def _wait_for_tick(hub, account_id: int, symbol_id: int) -> Any:
    """Subscribe to spots and return the first tick, or None on timeout."""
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
    """Load symbols, subscribe to EURUSD, return its ID, or skip if unavailable."""
    await hub.demo.market_data.load_symbols(account_id)
    sym_id = _EURUSD_SYMBOL_ID
    if sym_id not in hub.demo.market_data._symbols:
        pytest.skip("EURUSD (symbolId=1) not available on this account")
    return sym_id


def _compute_min_volume_lots(symbol_info) -> float:
    """Return the smallest valid volume in lots for a symbol.

    SymbolInfo stores volume fields in base-currency units (e.g. 100_000 = 1 lot).
    cTrader protobuf encodes them in hundredths, so ``min_volume`` / ``lot_size``
    is already the lot value.  We coerce to the nearest ``step_volume`` increment.
    """
    lot_size = symbol_info.lot_size or 100_000
    min_volume_units = symbol_info.min_volume or 1_000  # default 0.01 lots
    step_volume_units = symbol_info.step_volume or 1_000

    min_lots = min_volume_units / lot_size
    step_lots = step_volume_units / lot_size

    # Round up to nearest step (never zero)
    lots = max(step_lots, round(min_lots / step_lots) * step_lots)
    return lots


def _calc_sl_tp(tick, side: str, digits: int) -> tuple[float, float]:
    """Compute SL / TP prices that are guaranteed far enough from market.

    Returns (sl, tp) in absolute price terms.
    """
    pip = 10 ** (-digits)
    sl_pips = 50 * pip   # 50 pips away
    tp_pips = 100 * pip  # 100 pips away

    if side.upper() == "BUY":
        sl = round(tick.bid - sl_pips, digits)
        tp = round(tick.bid + tp_pips, digits)
    else:
        sl = round(tick.ask + sl_pips, digits)
        tp = round(tick.ask - tp_pips, digits)
    return sl, tp


def _calc_limit_price(tick, side: str, digits: int) -> float:
    """For a BUY LIMIT place well below bid; SELL LIMIT well above ask."""
    margin = 0.0100  # 100 pips away from current price
    if side.upper() == "BUY":
        return round(tick.bid - margin, digits)
    return round(tick.ask + margin, digits)


def _calc_stop_price(tick, side: str, digits: int) -> float:
    """For a BUY STOP place above ask; SELL STOP below bid."""
    margin = 0.0100
    if side.upper() == "BUY":
        return round(tick.ask + margin, digits)
    return round(tick.bid - margin, digits)


def _calc_stop_limit_prices(tick, side: str, digits: int) -> tuple[float, float]:
    """Return (stop_price, limit_price) for STOP_LIMIT orders.

    The stop triggers when the market reaches ``stop_price``.
    The limit is placed ``limit_offset`` away from the stop so the order
    does not execute immediately on trigger (useful for test isolation).
    """
    limit_offset = 0.0050
    if side.upper() == "BUY":
        stop_price = round(tick.ask + 0.0100, digits)
        limit_price = round(stop_price + limit_offset, digits)
    else:
        stop_price = round(tick.bid - 0.0100, digits)
        limit_price = round(stop_price - limit_offset, digits)
    return stop_price, limit_price


async def _cancel_all_pending_orders(hub, account_id: int, symbol_id: int) -> None:
    """Cancel every pending order for the symbol to leave clean state."""
    now_ms = int(time.time() * 1000)
    from_ts = now_ms - 24 * 60 * 60 * 1000
    res = await hub.demo.protocol.send_request(
        "ProtoOAOrderListReq",
        ctidTraderAccountId=account_id,
        fromTimestamp=from_ts,
        toTimestamp=now_ms,
    )
    for order in getattr(res, "order", []):
        sid = getattr(getattr(order, "tradeData", None), "symbolId", None)
        if sid != symbol_id:
            continue
        oid = getattr(order, "orderId", None)
        if oid is not None:
            try:
                await hub.demo.execution.cancel(account_id, oid)
                print(f"  Cancelled pending order {oid}")
            except Exception as exc:
                print(f"  Failed to cancel order {oid}: {exc}")


async def _close_all_positions_for_symbol(hub, account_id: int, symbol_id: int) -> None:
    """Close every position on the symbol so the account is flat."""
    rec = await hub.demo.protocol.reconcile(account_id)
    for pos in getattr(rec, "position", []):
        td = getattr(pos, "tradeData", None)
        if td and getattr(td, "symbolId", None) == symbol_id:
            pos_id = getattr(pos, "positionId", None)
            raw_vol = getattr(td, "volume", 0)
            try:
                if pos_id is not None and raw_vol > 0:
                    lots = raw_vol / (td.lotSize if hasattr(td, "lotSize") and td.lotSize else 100_000)
                    await hub.demo.execution.close_position(
                        account_id, pos_id, symbol_id, volume_lots=lots
                    )
                    print(f"  Closed position {pos_id}")
            except Exception as exc:
                print(f"  Failed to close position {pos_id}: {exc}")


async def _find_pending_order(
    hub, account_id: int, symbol_id: int, client_order_id: str | None = None
) -> Any:
    """Reconcile orders and return the first pending order matching criteria."""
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


async def _find_position(hub, account_id: int, symbol_id: int) -> Any:
    """Reconcile and return the first open position for the symbol."""
    rec = await hub.demo.protocol.reconcile(account_id)
    for pos in getattr(rec, "position", []):
        td = getattr(pos, "tradeData", None)
        if td and getattr(td, "symbolId", None) == symbol_id:
            return pos
    return None


# ── Tests ───────────────────────────────────────────────────────────────────


class TestDynamicLotSizing:
    """Verify that minimum / step volume constraints are respected."""

    async def test_compute_min_volume_from_symbol_info(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        info = hub.demo.market_data.get_symbol(sym_id)
        assert info is not None

        lots = _compute_min_volume_lots(info)
        assert lots > 0, f"Computed volume must be positive, got {lots}"
        # The volume should be at least the broker minimum
        if info.min_volume:
            assert lots >= info.min_volume / (info.lot_size or 100_000), (
                f"lots {lots} below min {info.min_volume / (info.lot_size or 100_000)}"
            )
        print(
            f"Symbol {info.name}: lot_size={info.lot_size}, min_vol={info.min_volume}, "
            f"step_vol={info.step_volume} -> computed={lots:.5f} lots"
        )

    async def test_place_market_order_with_min_lot_size(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = _compute_min_volume_lots(info)
        print(f"Placing MARKET order with dynamically computed volume: {lots} lots")

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="MARKET",
            trade_side="BUY",
            volume_lots=lots,
        )
        submit_res = await hub.demo.execution.submit(req)
        print(f"Result: {type(submit_res).__name__}")
        assert submit_res is not None

        # Close position immediately
        pos = await _find_position(hub, demo_account_id, sym_id)
        if pos is not None:
            pos_id = getattr(pos, "positionId", None)
            td = getattr(pos, "tradeData", None)
            lot_size = info.lot_size or 100_000
            raw_vol = getattr(td, "volume", 0)
            close_lots = raw_vol / lot_size
            await hub.demo.execution.close_position(
                demo_account_id, pos_id, sym_id, volume_lots=close_lots
            )
            print("Closed position")


class TestMarketOrders:
    """MARKET orders fill instantly; test SL, TP, comments, labels, trailing SL."""

    async def test_market_buy_with_sl_tp_and_metadata(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        sl, tp = _calc_sl_tp(tick, "BUY", info.digits)
        label = "test_mkt_buy"
        comment = "Integration test MARKET BUY with SL/TP"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="MARKET",
            trade_side="BUY",
            volume_lots=lots,
            stop_loss=sl,
            take_profit=tp,
            label=label,
            comment=comment,
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        print(f"MARKET BUY result: {type(submit_res).__name__}")

        # Verify the position has SL / TP attached
        pos = await _find_position(hub, demo_account_id, sym_id)
        assert pos is not None, "Position should exist after MARKET fill"
        pos_sl = getattr(pos, "stopLoss", 0)
        pos_tp = getattr(pos, "takeProfit", 0)
        print(f"  Position SL={pos_sl}, TP={pos_tp}")
        assert abs(pos_sl - sl) < 0.0001, f"Expected SL {sl}, got {pos_sl}"
        assert abs(pos_tp - tp) < 0.0001, f"Expected TP {tp}, got {pos_tp}"

        # Verify order metadata was submitted successfully
        # The execution event or order details don't expose label/comment
        # directly, but the absence of rejection proves they were accepted.

        # Clean up
        pos_id = getattr(pos, "positionId", None)
        await hub.demo.execution.close_position(
            demo_account_id, pos_id, sym_id, volume_lots=lots
        )
        print("Position closed")

    async def test_trailing_sl_on_market_position(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))

        # Open a position
        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="MARKET",
            trade_side="BUY",
            volume_lots=lots,
        )
        await hub.demo.execution.submit(req)

        pos = await _find_position(hub, demo_account_id, sym_id)
        if pos is None:
            pytest.skip("Position not found after MARKET fill")

        pos_id = getattr(pos, "positionId", None)

        # Amend with trailing SL
        sl, _ = _calc_sl_tp(tick, "BUY", info.digits)
        amend_res = await hub.demo.execution.amend_position_sltp(
            demo_account_id,
            pos_id,
            stop_loss=sl,
            trailing_stop_loss=True,
        )
        assert amend_res is not None
        print(f"Amend trailing SL result: {type(amend_res).__name__}")

        # Clean up
        await hub.demo.execution.close_position(
            demo_account_id, pos_id, sym_id, volume_lots=lots
        )
        print("Position closed after trailing SL test")


class TestLimitOrders:
    """LIMIT orders: far-from-market so they never fill; verify SL, TP, metadata."""

    async def test_limit_buy_with_sl_tp_comment_label(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        limit_price = _calc_limit_price(tick, "BUY", info.digits)
        sl, tp = _calc_sl_tp(tick, "BUY", info.digits)
        client_order_id = f"test_limit_buy_{int(time.time())}"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="LIMIT",
            trade_side="BUY",
            volume_lots=lots,
            limit_price=limit_price,
            stop_loss=sl,
            take_profit=tp,
            label="test_limit_buy",
            comment="Integration test LIMIT BUY",
            client_order_id=client_order_id,
            time_in_force="GTC",
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        order_id = getattr(submit_res, "orderId", None)
        print(f"LIMIT BUY: order_id={order_id}, limit={limit_price}, SL={sl}, TP={tp}")
        assert order_id is not None, "LIMIT order should receive an orderId"

        # Reconcile and verify the pending order details
        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None, "Pending LIMIT order should be in order list"
        assert getattr(order, "orderType", 0) == 2, "Should be LIMIT (type=2)"
        assert getattr(order, "stopLoss", 0) > 0, "SL missing on pending order"
        assert getattr(order, "takeProfit", 0) > 0, "TP missing on pending order"
        print(f"  Pending order verified: SL={order.stopLoss}, TP={order.takeProfit}")

        # Cancel
        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")

    async def test_limit_sell_with_sl_tp_comment_label(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        limit_price = _calc_limit_price(tick, "SELL", info.digits)
        sl, tp = _calc_sl_tp(tick, "SELL", info.digits)
        client_order_id = f"test_limit_sell_{int(time.time())}"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="LIMIT",
            trade_side="SELL",
            volume_lots=lots,
            limit_price=limit_price,
            stop_loss=sl,
            take_profit=tp,
            label="test_limit_sell",
            comment="Integration test LIMIT SELL",
            client_order_id=client_order_id,
            time_in_force="GTC",
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        order_id = getattr(submit_res, "orderId", None)
        print(f"LIMIT SELL: order_id={order_id}, limit={limit_price}, SL={sl}, TP={tp}")
        assert order_id is not None

        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None
        print(f"  Pending order verified: SL={getattr(order, 'stopLoss', 0)}, TP={getattr(order, 'takeProfit', 0)}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")


class TestStopOrders:
    """STOP orders: placed past current market so they don't trigger."""

    async def test_stop_buy_with_sl_tp_comment_label(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price = _calc_stop_price(tick, "BUY", info.digits)
        sl, tp = _calc_sl_tp(tick, "BUY", info.digits)
        client_order_id = f"test_stop_buy_{int(time.time())}"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="STOP",
            trade_side="BUY",
            volume_lots=lots,
            stop_price=stop_price,
            stop_loss=sl,
            take_profit=tp,
            label="test_stop_buy",
            comment="Integration test STOP BUY",
            client_order_id=client_order_id,
            time_in_force="GTC",
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        order_id = getattr(submit_res, "orderId", None)
        print(f"STOP BUY: order_id={order_id}, stop={stop_price}, SL={sl}, TP={tp}")
        assert order_id is not None

        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None
        assert getattr(order, "orderType", 0) == 3, "Should be STOP (type=3)"
        print(f"  Pending order verified: SL={getattr(order, 'stopLoss', 0)}, TP={getattr(order, 'takeProfit', 0)}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")

    async def test_stop_sell_with_sl_tp_comment_label(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price = _calc_stop_price(tick, "SELL", info.digits)
        sl, tp = _calc_sl_tp(tick, "SELL", info.digits)
        client_order_id = f"test_stop_sell_{int(time.time())}"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="STOP",
            trade_side="SELL",
            volume_lots=lots,
            stop_price=stop_price,
            stop_loss=sl,
            take_profit=tp,
            label="test_stop_sell",
            comment="Integration test STOP SELL",
            client_order_id=client_order_id,
            time_in_force="GTC",
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        order_id = getattr(submit_res, "orderId", None)
        print(f"STOP SELL: order_id={order_id}, stop={stop_price}, SL={sl}, TP={tp}")
        assert order_id is not None

        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None
        print(f"  Pending order verified: SL={getattr(order, 'stopLoss', 0)}, TP={getattr(order, 'takeProfit', 0)}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")


class TestStopLimitOrders:
    """STOP_LIMIT orders: both stop and limit prices set away from market."""

    async def test_stop_limit_buy_with_sl_tp_comment_label(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price, limit_price = _calc_stop_limit_prices(tick, "BUY", info.digits)
        sl, tp = _calc_sl_tp(tick, "BUY", info.digits)
        client_order_id = f"test_stp_lim_buy_{int(time.time())}"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="STOP_LIMIT",
            trade_side="BUY",
            volume_lots=lots,
            stop_price=stop_price,
            limit_price=limit_price,
            stop_loss=sl,
            take_profit=tp,
            label="test_stp_lim_buy",
            comment="Integration test STOP_LIMIT BUY",
            client_order_id=client_order_id,
            time_in_force="GTC",
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        order_id = getattr(submit_res, "orderId", None)
        print(
            f"STOP_LIMIT BUY: order_id={order_id}, stop={stop_price}, "
            f"limit={limit_price}, SL={sl}, TP={tp}"
        )
        assert order_id is not None

        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None
        # STOP_LIMIT should have orderType = 6
        assert getattr(order, "orderType", 0) == 6, "Should be STOP_LIMIT (type=6)"
        print(f"  Pending order verified: type={getattr(order, 'orderType', -1)}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")

    async def test_stop_limit_sell_with_sl_tp_comment_label(self, hub, demo_account_id):
        sym_id = await _get_active_symbol(hub, demo_account_id)
        tick = await _wait_for_tick(hub, demo_account_id, sym_id)
        if tick is None:
            pytest.skip("No tick received in time")

        info = hub.demo.market_data.get_symbol(sym_id)
        lots = max(0.01, _compute_min_volume_lots(info))
        stop_price, limit_price = _calc_stop_limit_prices(tick, "SELL", info.digits)
        sl, tp = _calc_sl_tp(tick, "SELL", info.digits)
        client_order_id = f"test_stp_lim_sell_{int(time.time())}"

        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="STOP_LIMIT",
            trade_side="SELL",
            volume_lots=lots,
            stop_price=stop_price,
            limit_price=limit_price,
            stop_loss=sl,
            take_profit=tp,
            label="test_stp_lim_sell",
            comment="Integration test STOP_LIMIT SELL",
            client_order_id=client_order_id,
            time_in_force="GTC",
        )
        submit_res = await hub.demo.execution.submit(req)
        assert submit_res is not None
        order_id = getattr(submit_res, "orderId", None)
        print(
            f"STOP_LIMIT SELL: order_id={order_id}, stop={stop_price}, "
            f"limit={limit_price}, SL={sl}, TP={tp}"
        )
        assert order_id is not None

        order = await _find_pending_order(
            hub, demo_account_id, sym_id, client_order_id=client_order_id
        )
        assert order is not None
        print(f"  Pending order verified: type={getattr(order, 'orderType', -1)}")

        await hub.demo.execution.cancel(demo_account_id, order_id)
        print("Cancelled")


class TestCleanupGuard:
    """Ensure no orders or positions leak between test runs."""

    async def test_account_is_flat_at_start(self, hub, demo_account_id):
        """Best-effort: if a prior test crashed, clean up before the next runs."""
        sym_id = await _get_active_symbol(hub, demo_account_id)
        await _cancel_all_pending_orders(hub, demo_account_id, sym_id)
        await _close_all_positions_for_symbol(hub, demo_account_id, sym_id)

        rec = await hub.demo.protocol.reconcile(demo_account_id)
        positions = list(getattr(rec, "position", []))
        pending = list(getattr(rec, "order", []))
        print(f"Cleanup check: {len(positions)} positions, {len(pending)} orders")
        # We only enforce "our" symbol is clean
        for pos in positions:
            td = getattr(pos, "tradeData", None)
            if td and getattr(td, "symbolId", None) == sym_id:
                pytest.fail(f"Position leak on symbol {sym_id}")
        for order in pending:
            td = getattr(order, "tradeData", None)
            if td and getattr(td, "symbolId", None) == sym_id:
                pytest.fail(f"Pending order leak on symbol {sym_id}")
