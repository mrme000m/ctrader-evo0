"""Account snapshot fetching using the server's existing manager connection.

Unlike :mod:`ctrader_openapi.client.session` which creates a **new**
connection per account, this module reuses the
:class:`MultiAccountSessionManager` that is already wired into the
aiohttp application.  This avoids:

*   TCP connection churn (opening/closing a socket per API call)
*   Double token refresh (the manager's connection is already authenticated)
*   Token-revocation race conditions between concurrent sessions
"""

from __future__ import annotations

import logging
from typing import Any

from ctrader_openapi.client.connection import MultiAccountSessionManager
from ctrader_openapi.common.constants import VOLUME_SCALE

logger = logging.getLogger(__name__)


async def fetch_account_snapshot(
    manager: MultiAccountSessionManager,
    account_id: int,
    is_live: bool,
) -> dict[str, Any]:
    """Fetch a full trading-account snapshot from the manager's live connection.

    Parameters
    ----------
    manager:
        The shared session manager (already connected via ``/api/connect-all``).
    account_id:
        The cTID trader account ID.
    is_live:
        ``True`` for live environment, ``False`` for demo.

    Returns
    -------
    dict
        Dictionary with keys: ``account_id``, ``environment``, ``balance``,
        ``equity``, ``unrealized_pnl``, ``money_digits``, ``currency``,
        ``leverage``, ``broker_name``, ``positions``, ``pending_orders``,
        ``orders_24h``, ``deals_24h``.

    Raises
    ------
    RuntimeError
        If the environment connection is not open.
    """
    conn = manager.get_connection(is_live)
    if not conn.is_connected:
        raise RuntimeError(
            f"{'live' if is_live else 'demo'} connection is not open. "
            "Call /api/connect-all first."
        )

    protocol = conn.protocol
    execution = conn.execution
    market_data = conn.market_data

    # 1. Trader profile (balance, currency, leverage, broker)
    trader_res = await protocol.get_trader(account_id)
    trader = getattr(trader_res, "trader", None)
    money_digits = getattr(trader, "moneyDigits", 2) or 2
    divisor = 10 ** money_digits
    balance = getattr(trader, "balance", 0) / divisor

    # 2. Reconcile (positions + pending orders)
    rec_res = await protocol.reconcile(account_id)

    # 3. Unrealized PnL
    pnl_res = await execution.get_unrealized_pnl(account_id)
    total_pnl = sum(
        (
            getattr(item, "netUnrealizedPnL", getattr(item, "grossUnrealizedPnL", 0))
            or 0
        )
        / divisor
        for item in list(getattr(pnl_res, "positionUnrealizedPnL", []))
    )

    # 4. 24-hour orders & deals
    import time

    now_ms = int(time.time() * 1000)
    day_ago_ms = now_ms - 24 * 60 * 60 * 1000

    orders_res = await protocol.send_request(
        "ProtoOAOrderListReq",
        ctidTraderAccountId=account_id,
        fromTimestamp=day_ago_ms,
        toTimestamp=now_ms,
    )
    deals_res = await protocol.send_request(
        "ProtoOADealListReq",
        ctidTraderAccountId=account_id,
        fromTimestamp=day_ago_ms,
        toTimestamp=now_ms,
        maxRows=1000,
    )

    positions = []
    for pos in list(getattr(rec_res, "position", [])):
        td = getattr(pos, "tradeData", None)
        positions.append(
            {
                "position_id": getattr(pos, "positionId", None),
                "symbol": _sym_name(getattr(td, "symbolId", None), market_data) if td else "—",
                "side": _side_name(getattr(td, "tradeSide", 0)) if td else "—",
                "volume_lots": _vol_lots(td, market_data) if td else 0.0,
                "open_price": getattr(pos, "price", 0) or None,
                "stop_loss": _price(getattr(pos, "stopLoss", 0), divisor),
                "take_profit": _price(getattr(pos, "takeProfit", 0), divisor),
                "swap": getattr(pos, "swap", 0) / divisor,
                "commission": getattr(pos, "commission", 0) / divisor,
                "used_margin": getattr(pos, "usedMargin", 0) / divisor,
            }
        )

    pending_orders = []
    for order in list(getattr(rec_res, "order", [])):
        td = getattr(order, "tradeData", None)
        if getattr(order, "orderStatus", 0) != 1:
            continue
        pending_orders.append(
            {
                "order_id": getattr(order, "orderId", None),
                "symbol": _sym_name(getattr(td, "symbolId", None), market_data) if td else "—",
                "side": _side_name(getattr(td, "tradeSide", 0)) if td else "—",
                "volume_lots": _vol_lots(td, market_data) if td else 0.0,
                "order_type": _order_type_name(getattr(order, "orderType", 0)),
                "limit_price": _price(getattr(order, "limitPrice", 0), divisor),
                "stop_price": _price(getattr(order, "stopPrice", 0), divisor),
                "stop_loss": _price(getattr(order, "stopLoss", 0), divisor),
                "take_profit": _price(getattr(order, "takeProfit", 0), divisor),
            }
        )

    return {
        "account_id": account_id,
        "environment": "live" if is_live else "demo",
        "balance": balance,
        "equity": balance + total_pnl,
        "unrealized_pnl": total_pnl,
        "money_digits": money_digits,
        "currency": getattr(trader, "depositCurrency", "") if trader else "",
        "leverage": getattr(trader, "leverageInCents", 0) / 100 if trader else 0.0,
        "broker_name": getattr(trader, "brokerName", "") if trader else "",
        "positions": positions,
        "pending_orders": pending_orders,
        "orders_24h": [
            _fmt_order(o, market_data, divisor)
            for o in list(getattr(orders_res, "order", []))
        ],
        "deals_24h": [
            _fmt_deal(d, market_data, divisor)
            for d in list(getattr(deals_res, "deal", []))
        ],
    }


# ── Formatting helpers (copied from old rest.py to avoid cross-import issues) ─


def _side_name(code: int) -> str:
    return {1: "BUY", 2: "SELL"}.get(code, str(code))


def _order_type_name(code: int) -> str:
    return {
        1: "MARKET",
        2: "LIMIT",
        3: "STOP",
        4: "STOP_LOSS_TAKE_PROFIT",
        5: "MARKET_RANGE",
        6: "STOP_LIMIT",
    }.get(code, str(code))


def _price(raw: int, divisor: float) -> float | None:
    return raw / divisor if raw else None


def _vol_lots(td: Any, market_data: Any) -> float:
    sym_id = getattr(td, "symbolId", None)
    raw = getattr(td, "volume", 0)
    if sym_id is None:
        return raw / VOLUME_SCALE / 100_000
    info = market_data.get_symbol(sym_id)
    lot_size = info.lot_size if info and info.lot_size else 100_000
    return raw / VOLUME_SCALE / lot_size


def _sym_name(sym_id: int | None, market_data: Any) -> str:
    if sym_id is None:
        return "—"
    info = market_data.get_symbol(sym_id)
    return info.name if info else f"ID:{sym_id}"


def _fmt_order(order: Any, market_data: Any, divisor: float) -> dict[str, Any]:
    td = getattr(order, "tradeData", None)
    sym = market_data.get_symbol(getattr(td, "symbolId", None)) if td else None
    return {
        "order_id": getattr(order, "orderId", None),
        "symbol": sym.name if sym else (getattr(td, "symbolId", None) if td else None),
        "side": _side_name(getattr(td, "tradeSide", 0)) if td else "—",
        "volume_lots": _vol_lots(td, market_data) if td else 0.0,
        "order_type": _order_type_name(getattr(order, "orderType", 0)),
        "status": {
            1: "ACCEPTED",
            2: "FILLED",
            3: "REJECTED",
            4: "EXPIRED",
            5: "CANCELLED",
        }.get(getattr(order, "orderStatus", 0), str(getattr(order, "orderStatus", 0))),
    }


def _fmt_deal(deal: Any, market_data: Any, divisor: float) -> dict[str, Any]:
    sym = market_data.get_symbol(getattr(deal, "symbolId", None))
    return {
        "deal_id": getattr(deal, "dealId", None),
        "symbol": sym.name if sym else getattr(deal, "symbolId", None),
        "side": _side_name(getattr(deal, "tradeSide", 0)),
        "volume": getattr(deal, "volume", 0),
        "filled_volume": getattr(deal, "filledVolume", 0),
        "price": getattr(deal, "executionPrice", 0) / divisor,
        "commission": getattr(deal, "commission", 0) / divisor,
        "status": {
            2: "FILLED",
            3: "PARTIALLY_FILLED",
            4: "REJECTED",
            5: "INTERNALLY_REJECTED",
            6: "ERROR",
            7: "MISSED",
        }.get(getattr(deal, "dealStatus", 0), str(getattr(deal, "dealStatus", 0))),
    }


__all__ = ["fetch_account_snapshot"]
