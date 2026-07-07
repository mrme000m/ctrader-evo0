"""Integration tests for trading, queries, and account exploration.

These tests exercise the full stack against **demo.ctraderapi.com** using a
real account token.  Orders are placed with **0.01 lots** and immediately
closed/cancelled to minimise state changes.
"""

from __future__ import annotations

import time

import pytest

from ctrader_openapi.common.models import OrderRequest

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


class TestMarginAndPnL:
    async def test_get_expected_margin(self, hub, demo_account_id):
        res = await hub.get_expected_margin(
            demo_account_id, symbol_id=1, volume_lots=0.01, is_live=False
        )
        assert res is not None
        assert isinstance(res, list)
        print(f"Expected margin items: {len(res)}")
        if res:
            m = res[0]
            assert m.volume > 0
            assert m.buy_margin >= 0
            assert m.sell_margin >= 0

    async def test_get_unrealized_pnl(self, hub, demo_account_id):
        res = await hub.get_unrealized_pnl(demo_account_id, is_live=False)
        assert res is not None
        assert isinstance(res, list)
        print(f"Unrealized PnL items: {len(res)}")
        if res:
            p = res[0]
            assert p.position_id is not None
            assert isinstance(p.gross_pnl, float)
            assert isinstance(p.net_pnl, float)

    async def test_get_margin_call_list(self, hub, demo_account_id):
        res = await hub.get_margin_call_list(demo_account_id, is_live=False)
        assert res is not None
        calls = list(getattr(res, "marginCall", []))
        print(f"Margin calls: {len(calls)}")


class TestCashFlow:
    async def test_get_cash_flow_history(self, hub, demo_account_id):
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 7 * 24 * 60 * 60 * 1000  # 1 week
        res = await hub.get_cash_flow_history(
            demo_account_id, from_ts, now_ms, is_live=False
        )
        assert res is not None
        flows = list(getattr(res, "depositWithdraw", []))
        print(f"Cash flow items: {len(flows)}")


class TestDealAndOrderQueries:
    async def test_get_deal_list(self, hub, demo_account_id):
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 7 * 24 * 60 * 60 * 1000
        # Use protocol-level direct request since deal list has a time window
        res = await hub.demo.protocol.send_request(
            "ProtoOADealListReq",
            ctidTraderAccountId=demo_account_id,
            fromTimestamp=from_ts,
            toTimestamp=now_ms,
        )
        assert res is not None
        deals = list(getattr(res, "deal", []))
        print(f"Deals in last week: {len(deals)}")

    async def test_get_order_list(self, hub, demo_account_id):
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 7 * 24 * 60 * 60 * 1000
        res = await hub.demo.protocol.send_request(
            "ProtoOAOrderListReq",
            ctidTraderAccountId=demo_account_id,
            fromTimestamp=from_ts,
            toTimestamp=now_ms,
        )
        assert res is not None
        orders = list(getattr(res, "order", []))
        print(f"Orders in last week: {len(orders)}")

    async def test_get_dynamic_leverage_by_id(self, hub, demo_account_id):
        from ctrader_openapi.client.protocol import CTraderProtocolError
        try:
            res = await hub.get_dynamic_leverage_by_id(
                demo_account_id, 1, is_live=False
            )
            assert res is not None
        except CTraderProtocolError as exc:
            if "No Dynamic Leverage exists" in str(exc):
                pytest.skip("No dynamic leverage entry with ID 1")
            raise

    async def test_get_trader(self, session, demo_account_id):
        res = await session.protocol.get_trader(demo_account_id)
        assert res is not None
        trader = getattr(res, "trader", None)
        if trader:
            print(f"Trader balance: {trader.balance} {getattr(trader, 'brokerName', 'N/A')}")

    async def test_get_ctid_profile_by_token(self, hub, demo_access_token):
        res = await hub.get_ctid_profile_by_token(demo_access_token)
        assert res is not None


class TestOrderLifecycle:
    """Place tiny orders and immediately clean up.

    We use 0.01 lots on a volatile symbol and close/cancel as fast as
    possible so the account state is minimally affected.
    """

    async def test_place_and_cancel_pending_order(self, hub, demo_account_id):
        """Place a LIMIT order far from market and cancel it."""
        # Get a symbol with known price
        await hub.demo.market_data.load_symbols(demo_account_id)
        sym_id = 1  # EURUSD
        if sym_id not in hub.demo.market_data._symbols:
            pytest.skip("EURUSD not available")

        tick = hub.demo.market_data.get_last_tick(sym_id)
        if tick is None:
            # Subscribe briefly to get a price
            await hub.subscribe_spots(demo_account_id, [sym_id], is_live=False)
            import asyncio
            for _ in range(20):
                tick = hub.demo.market_data.get_last_tick(sym_id)
                if tick:
                    break
                await asyncio.sleep(0.25)
        if tick is None:
            pytest.skip("No tick available to place order")

        # Place limit 500 pips away so it doesn't fill
        limit_price = round(tick.bid - 0.05, 5)
        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="LIMIT",
            trade_side="BUY",
            volume_lots=0.01,
            limit_price=limit_price,
        )
        submit_res = await hub.demo.execution.submit(req)
        order_id = getattr(submit_res, "orderId", None)
        print(f"Placed limit order: {order_id} at {limit_price}")
        assert order_id is not None or submit_res is not None

        # Cancel if we got an order ID
        if order_id:
            cancel_res = await hub.demo.execution.cancel(demo_account_id, order_id)
            print(f"Cancel result: {type(cancel_res).__name__}")

    async def test_place_market_order_and_close_position(self, hub, demo_account_id):
        """Place a tiny MARKET order and immediately close the position."""
        await hub.demo.market_data.load_symbols(demo_account_id)
        sym_id = 1
        if sym_id not in hub.demo.market_data._symbols:
            pytest.skip("EURUSD not available")

        # Submit market buy
        req = OrderRequest(
            account_id=demo_account_id,
            symbol_id=sym_id,
            order_type="MARKET",
            trade_side="BUY",
            volume_lots=0.01,
        )
        submit_res = await hub.demo.execution.submit(req)
        print(f"Market order result: {type(submit_res).__name__}")

        # Reconcile to find the new position
        rec = await hub.demo.protocol.reconcile(demo_account_id)
        positions = list(getattr(rec, "position", []))
        target_pos = None
        for pos in positions:
            td = getattr(pos, "tradeData", None)
            if td and getattr(td, "symbolId", None) == sym_id:
                target_pos = pos
                break

        if target_pos is None:
            pytest.skip("Position not found (order may have been rejected)")

        pos_id = getattr(target_pos, "positionId", None)
        print(f"Opened position: {pos_id}")

        # Close position
        close_res = await hub.demo.execution.close_position(
            demo_account_id, pos_id, sym_id, volume_lots=0.01
        )
        print(f"Close result: {type(close_res).__name__}")
        assert close_res is not None

    async def test_amend_position_sltp(self, hub, demo_account_id):
        """Amend SL/TP on an existing position — or skip if none."""
        rec = await hub.demo.protocol.reconcile(demo_account_id)
        positions = list(getattr(rec, "position", []))
        if not positions:
            pytest.skip("No open positions to amend")

        pos = positions[0]
        pos_id = getattr(pos, "positionId", None)
        sym_id = getattr(getattr(pos, "tradeData", None), "symbolId", None)
        if pos_id is None:
            pytest.skip("Position ID missing")

        # Set SL/TP
        sl = getattr(pos, "price", 1.0) - 0.01 if getattr(pos, "price", 0) else 1.0
        tp = getattr(pos, "price", 1.0) + 0.01 if getattr(pos, "price", 0) else 1.02
        res = await hub.demo.execution.amend_position_sltp(
            demo_account_id, pos_id, stop_loss=sl, take_profit=tp
        )
        assert res is not None
        print(f"Amend SL/TP result: {type(res).__name__}")

    async def test_get_deal_list_by_position_id(self, hub, demo_account_id):
        rec = await hub.demo.protocol.reconcile(demo_account_id)
        positions = list(getattr(rec, "position", []))
        if not positions:
            pytest.skip("No open positions to query deals for")
        pos_id = getattr(positions[0], "positionId", None)
        if pos_id is None:
            pytest.skip("Position ID missing")
        res = await hub.get_deal_list_by_position_id(
            demo_account_id, pos_id, is_live=False
        )
        assert res is not None
        deals = list(getattr(res, "deal", []))
        print(f"Deals for pos {pos_id}: {len(deals)}")

    async def test_get_order_list_by_position_id(self, hub, demo_account_id):
        rec = await hub.demo.protocol.reconcile(demo_account_id)
        positions = list(getattr(rec, "position", []))
        if not positions:
            pytest.skip("No open positions to query orders for")
        pos_id = getattr(positions[0], "positionId", None)
        if pos_id is None:
            pytest.skip("Position ID missing")
        res = await hub.get_order_list_by_position_id(
            demo_account_id, pos_id, is_live=False
        )
        assert res is not None
        orders = list(getattr(res, "order", []))
        print(f"Orders for pos {pos_id}: {len(orders)}")

    async def test_get_deal_offset_list(self, hub, demo_account_id):
        # Need a filled deal to query offsets — search recent deals
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 7 * 24 * 60 * 60 * 1000
        deal_res = await hub.demo.protocol.send_request(
            "ProtoOADealListReq",
            ctidTraderAccountId=demo_account_id,
            fromTimestamp=from_ts,
            toTimestamp=now_ms,
        )
        deals = list(getattr(deal_res, "deal", []))
        if not deals:
            pytest.skip("No recent deals to query offsets")
        deal_id = getattr(deals[0], "dealId", None)
        if deal_id is None:
            pytest.skip("Deal ID missing")
        res = await hub.get_deal_offset_list(
            demo_account_id, deal_id, is_live=False
        )
        assert res is not None
        print(f"Deal offsets: {res}")
