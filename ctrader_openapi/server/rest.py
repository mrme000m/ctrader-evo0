"""REST route handlers for the dashboard and trading API.

This file contains **route handlers only**.  All web-based OAuth logic has
been extracted to :mod:`ctrader_openapi.server.oauth_controller` and account
snapshot logic lives in :mod:`ctrader_openapi.server.account_snapshot`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from aiohttp import web

from ctrader_openapi.client.connection import MultiAccountSessionManager
from ctrader_openapi.client.protocol import CTraderProtocolError
from ctrader_openapi.server import accounts
from ctrader_openapi.server.account_snapshot import fetch_account_snapshot
from ctrader_openapi.server.config import ServerConfig
from ctrader_openapi.server.oauth_controller import OAuthController

# Health and metrics endpoints have moved to ctrader_openapi.server.routes.health
# Re-export for backward compatibility.
from ctrader_openapi.server.routes.health import health, metrics  # noqa: F401
from ctrader_openapi.server.webui import _template_path

logger = logging.getLogger(__name__)

_TEMPLATE_DIR = _template_path()
_HTML_PATH = _TEMPLATE_DIR / "index.html"
_ACCOUNT_HTML_PATH = _TEMPLATE_DIR / "account.html"
HTML_TEMPLATE = _HTML_PATH.read_text() if _HTML_PATH.exists() else "<h1>cTrader Dashboard</h1>"
ACCOUNT_HTML_TEMPLATE = _ACCOUNT_HTML_PATH.read_text() if _ACCOUNT_HTML_PATH.exists() else "<h1>Account Monitor</h1>"


# ── Request accessors ────────────────────────────────────────────────────────


def _server_cfg(request: web.Request) -> ServerConfig:
    return request.app["server_cfg"]


def _store(request: web.Request) -> accounts.AccountStore:
    return request.app["store"]


def _manager(request: web.Request) -> MultiAccountSessionManager:
    return request.app["manager"]


def _oauth(request: web.Request) -> OAuthController:
    """Lazily create an OAuthController from the server config."""
    key = "_oauth_ctrl"
    ctrl = request.app.get(key)
    if ctrl is None:
        ctrl = OAuthController(_server_cfg(request))
        request.app[key] = ctrl
    return ctrl


# ── Account lifecycle helpers ─────────────────────────────────────────────────


async def _ensure_accounts_added(
    manager: MultiAccountSessionManager, store: accounts.AccountStore
) -> None:
    saved = store.list_accounts()
    for meta in saved:
        account_id = int(meta["accountId"])
        is_live = bool(meta.get("live"))
        conn = manager.get_connection(is_live)
        if account_id in conn.accounts:
            continue
        full = store.get_account(account_id)
        if full and full.get("access_token"):
            await manager.add_account(
                account_id=account_id,
                access_token=full["access_token"],
                is_live=is_live,
                metadata={
                    k: meta.get(k)
                    for k in (
                        "brokerName",
                        "brokerTitle",
                        "depositCurrency",
                        "accountNumber",
                        "accountStatus",
                        "traderAccountType",
                    )
                },
            )


async def _ensure_conn(manager: MultiAccountSessionManager, is_live: bool) -> None:
    conn = manager.get_connection(is_live)
    if not conn.is_connected:
        await conn.connect()


# ── Routes ───────────────────────────────────────────────────────────────────


async def index(request: web.Request) -> web.Response:
    return web.Response(text=HTML_TEMPLATE, content_type="text/html")


async def account_page(request: web.Request) -> web.Response:
    """Serve the per-account live monitor page."""
    return web.Response(text=ACCOUNT_HTML_TEMPLATE, content_type="text/html")


# ── OAuth routes (now delegated to OAuthController) ──────────────────────────


async def api_connect(request: web.Request) -> web.Response:
    """Redirect the browser to the cTrader OAuth consent screen."""
    cfg = _server_cfg(request)
    if not cfg.client_id:
        return web.json_response({"error": "Missing CTRADER_CLIENT_ID"}, status=500)
    url = _oauth(request).build_consent_url()
    raise web.HTTPFound(url)


async def callback(request: web.Request) -> web.Response:
    """Handle OAuth callback, exchange code, discover accounts, store tokens."""
    try:
        result = await _oauth(request).handle_callback(
            code=request.query.get("code"),
            state=request.query.get("state"),
            error=request.query.get("error"),
        )
    except RuntimeError as exc:
        return web.Response(text=str(exc), status=400)

    store = _store(request)
    manager = _manager(request)
    discovered = result["accounts"]
    if not discovered:
        store.upsert_account(
            account_id="unknown",
            access_token=result["access_token"],
            refresh_token=result["refresh_token"],
            expires_at=result["expires_at"],
            brokerName="Unknown (discovery failed)",
        )
        raise web.HTTPFound("/?added=1&failed_discovery=1")

    for acc in discovered:
        account_id = acc["accountId"]
        is_live = bool(acc.get("live"))
        store.upsert_account(
            account_id=account_id,
            access_token=result["access_token"],
            refresh_token=result["refresh_token"],
            expires_at=result["expires_at"],
            brokerName=acc.get("brokerName", ""),
            brokerTitle=acc.get("brokerTitle", ""),
            depositCurrency=acc.get("depositCurrency", ""),
            leverage=acc.get("leverage"),
            leverageInCents=acc.get("leverageInCents"),
            balance=acc.get("balance"),
            accountStatus=acc.get("accountStatus", ""),
            traderAccountType=acc.get("traderAccountType", ""),
            moneyDigits=acc.get("moneyDigits"),
            accountNumber=acc.get("accountNumber"),
            swapFree=acc.get("swapFree"),
            deleted=acc.get("deleted"),
            brokerAccountDisplayName=acc.get("brokerAccountDisplayName", ""),
            live=acc.get("live"),
            userId=result["user_id"],
        )
        conn = manager.get_connection(is_live)
        if int(account_id) not in conn.accounts:
            try:
                if not conn.is_connected:
                    await conn.connect()
                await manager.add_account(
                    account_id=int(account_id),
                    access_token=result["access_token"],
                    is_live=is_live,
                    metadata={
                        "brokerName": acc.get("brokerName", ""),
                        "brokerTitle": acc.get("brokerTitle", ""),
                        "depositCurrency": acc.get("depositCurrency", ""),
                        "accountNumber": acc.get("accountNumber"),
                        "accountStatus": acc.get("accountStatus", ""),
                        "traderAccountType": acc.get("traderAccountType", ""),
                    },
                )
                logger.info("Account %d added to %s connection after OAuth", int(account_id), "live" if is_live else "demo")
            except Exception as exc:
                logger.warning("Failed to add account %d after OAuth: %s", int(account_id), exc)

    raise web.HTTPFound(f"/?added=1&accounts={len(discovered)}")


# ── Account management routes ────────────────────────────────────────────────


async def api_status(request: web.Request) -> web.Response:
    saved = _store(request).list_accounts()
    return web.json_response({
        "connected": len(saved) > 0,
        "saved_accounts": saved,
        "count": len(saved),
    })


async def api_accounts_saved(request: web.Request) -> web.Response:
    saved = _store(request).list_accounts()
    return web.json_response({"accounts": saved})


async def api_account_remove(request: web.Request) -> web.Response:
    account_id = request.match_info.get("account_id")
    if not account_id:
        return web.json_response({"error": "Missing account_id"}, status=400)
    ok = _store(request).remove_account(account_id)
    return web.json_response({"removed": ok})


async def api_accounts(request: web.Request) -> web.Response:
    body = await request.json()
    account_id = body.get("account_id")
    if not account_id:
        return web.json_response({"error": "Missing account_id"}, status=400)
    record = _store(request).get_account(account_id)
    if not record:
        return web.json_response({"error": "Account not found"}, status=404)
    try:
        ctrl = _oauth(request)
        result = await ctrl.fetch_accounts(record["access_token"])
        return web.json_response({"accounts": result})
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)


# ── Data snapshot route ──────────────────────────────────────────────────────


async def api_data(request: web.Request) -> web.Response:
    """Return a full account snapshot (balance, positions, orders, deals).

    Uses the **existing manager connection** rather than spawning a brand-new
    ``CTraderSession``.  This avoids token-refresh races and TCP churn.
    """
    body = await request.json()
    account_id = body.get("account_id")
    is_live = bool(body.get("is_live", False))
    if not account_id:
        return web.json_response({"error": "Missing account_id"}, status=400)

    manager = _manager(request)
    store = _store(request)

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        snapshot = await fetch_account_snapshot(
            manager, int(account_id), is_live
        )
        # Frontend expects the payload nested under "tcp"
        return web.json_response({"tcp": snapshot})
    except CTraderProtocolError as exc:
        # cTrader may return INVALID_REQUEST / INVALID_REQUEST / NOT_AUTHORIZED
        # when the account access token has expired or is mismatched.
        _auth_err = (
            "ACCESS_TOKEN" in exc.error_code
            or "ACCESS_DENIED" in exc.error_code
            or (
                exc.error_code in ("INVALID_REQUEST", "NOT_AUTHORIZED")
                and (exc.description or "").lower().find("not authorized") >= 0
            )
        )
        if _auth_err:
            logger.warning(
                "Token invalid for account %s: %s", account_id, exc
            )
            return web.json_response(
                {
                    "error": "INVALID_TOKEN",
                    "description": str(exc),
                    "account_id": account_id,
                },
                status=401,
            )
        logger.exception("fetch_account_snapshot failed")
        return web.json_response({"error": str(exc)}, status=500)
    except Exception as exc:
        logger.exception("fetch_account_snapshot failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_connect_all(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    try:
        await _ensure_accounts_added(manager, store)
        await asyncio.gather(
            _ensure_conn(manager, False),
            _ensure_conn(manager, True),
            return_exceptions=True,
        )
        demo = manager.get_connection(False)
        live = manager.get_connection(True)
        return web.json_response({
            "demo_connected": demo.is_connected,
            "live_connected": live.is_connected,
            "demo_accounts": list(demo.accounts),
            "live_accounts": list(live.accounts),
        })
    except Exception as exc:
        logger.exception("connect-all failed")
        return web.json_response({"error": str(exc)}, status=500)


# ── Trading routes ───────────────────────────────────────────────────────────


@dataclass
class TradeRequest:
    account_ids: list[int] | str
    symbol_id: int
    order_type: str
    trade_side: str
    volume_lots: float
    limit_price: float | None = None
    stop_price: float | None = None
    stop_loss: float | None = None
    take_profit: float | None = None
    relative_stop_loss: float | None = None
    relative_take_profit: float | None = None
    time_in_force: str | None = None
    label: str | None = None
    comment: str | None = None
    expiration_timestamp: int | None = None
    position_id: int | None = None
    slippage_in_points: int | None = None
    base_slippage_price: float | None = None
    guaranteed_stop_loss: bool | None = None
    trailing_stop_loss: bool | None = None
    stop_trigger_method: str | None = None


async def api_trade(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()

    account_ids = body.get("account_ids")
    if account_ids != "all" and not isinstance(account_ids, list):
        return web.json_response(
            {"error": "account_ids must be 'all' or a list of ids"}, status=400
        )

    try:
        req = TradeRequest(
            account_ids=account_ids,  # type: ignore[arg-type]
            symbol_id=int(body["symbol_id"]),
            order_type=body.get("order_type", "MARKET").upper(),
            trade_side=body["trade_side"].upper(),
            volume_lots=float(body["volume_lots"]),
            limit_price=body.get("limit_price"),
            stop_price=body.get("stop_price"),
            stop_loss=body.get("stop_loss"),
            take_profit=body.get("take_profit"),
            relative_stop_loss=body.get("relative_stop_loss"),
            relative_take_profit=body.get("relative_take_profit"),
            time_in_force=body.get("time_in_force"),
            label=body.get("label"),
            comment=body.get("comment"),
            expiration_timestamp=body.get("expiration_timestamp"),
            position_id=body.get("position_id"),
            slippage_in_points=body.get("slippage_in_points"),
            base_slippage_price=body.get("base_slippage_price"),
            guaranteed_stop_loss=body.get("guaranteed_stop_loss"),
            trailing_stop_loss=body.get("trailing_stop_loss"),
            stop_trigger_method=body.get("stop_trigger_method"),
        )
        result = await _execute_trade(manager, store, req)
        return web.json_response(result)
    except Exception as exc:
        logger.exception("trade failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_subscribe_spots(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    symbol_ids = [int(s) for s in body.get("symbol_ids", [])]
    is_live = bool(body.get("is_live", False))
    if not symbol_ids:
        return web.json_response({"error": "symbol_ids required"}, status=400)

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        await manager.subscribe_spots(account_id, symbol_ids, is_live)
        return web.json_response({
            "subscribed": True,
            "account_id": account_id,
            "symbol_ids": symbol_ids,
        })
    except Exception as exc:
        logger.exception("subscribe_spots failed")
        return web.json_response({"error": str(exc)}, status=500)


# ── Query routes ─────────────────────────────────────────────────────────────


async def api_historical_bars(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    symbol_id = int(body["symbol_id"])
    period = body["period"]
    from_ts = int(body.get("from_timestamp", 0))
    to_ts = int(body.get("to_timestamp", 0))
    count = int(body.get("count", 0))
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        bars = await conn.market_data.get_historical_bars(
            account_id, symbol_id, period, from_ts, to_ts, count
        )
        return web.json_response({
            "bars": [
                {
                    "timestamp_ms": b.timestamp_ms,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                }
                for b in bars
            ]
        })
    except Exception as exc:
        logger.exception("historical_bars failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_historical_ticks(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    symbol_id = int(body["symbol_id"])
    from_ts = int(body["from_timestamp"])
    to_ts = int(body["to_timestamp"])
    quote_type = int(body.get("quote_type", 1))
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        ticks = await conn.market_data.get_historical_ticks(
            account_id, symbol_id, from_ts, to_ts, quote_type
        )
        return web.json_response({
            "ticks": [
                {
                    "timestamp_ms": t.timestamp_ms,
                    "bid": t.bid,
                    "ask": t.ask,
                }
                for t in ticks
            ]
        })
    except Exception as exc:
        logger.exception("historical_ticks failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_cash_flow(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    from_ts = int(body["from_timestamp"])
    to_ts = int(body["to_timestamp"])
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.get_cash_flow_history(account_id, from_ts, to_ts)
        return web.json_response({
            "deposit_withdraw": [
                {"type": getattr(d, "type", None), "amount": getattr(d, "amount", 0)}
                for d in getattr(result, "depositWithdraw", [])
            ]
        })
    except Exception as exc:
        logger.exception("cash_flow failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_symbol_categories(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.get_symbol_category_list(account_id)
        return web.json_response({
            "categories": [
                {"id": c.id, "name": c.name}
                for c in result
            ]
        })
    except Exception as exc:
        logger.exception("symbol_categories failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_assets(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.get_asset_list(account_id)
        return web.json_response({
            "assets": [
                {
                    "assetId": a.asset_id,
                    "name": a.name,
                    "displayName": a.display_name,
                }
                for a in result
            ]
        })
    except Exception as exc:
        logger.exception("assets failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_expected_margin(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    symbol_id = int(body["symbol_id"])
    volume_lots = float(body["volume_lots"])
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.execution.get_expected_margin(
            account_id, symbol_id, volume_lots
        )
        return web.json_response({
            "margin": [
                {
                    "volume": m.volume,
                    "buyMargin": m.buy_margin,
                    "sellMargin": m.sell_margin,
                }
                for m in result
            ]
        })
    except Exception as exc:
        logger.exception("expected_margin failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_unrealized_pnl(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.execution.get_unrealized_pnl(account_id)
        return web.json_response({
            "positionUnrealizedPnL": [
                {
                    "positionId": p.position_id,
                    "netUnrealizedPnL": p.net_pnl,
                    "grossUnrealizedPnL": p.gross_pnl,
                }
                for p in result
            ]
        })
    except Exception as exc:
        logger.exception("unrealized_pnl failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_margin_calls(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.get_margin_call_list(account_id)
        return web.json_response({
            "margin_calls": [
                {
                    "marginCallType": getattr(m, "marginCallType", None),
                    "marginLevelThreshold": getattr(m, "marginLevelThreshold", 0),
                }
                for m in getattr(result, "marginCall", [])
            ]
        })
    except Exception as exc:
        logger.exception("margin_calls failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_deal_list(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    position_id = int(body.get("position_id", 0))
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.get_deal_list_by_position_id(account_id, position_id)
        return web.json_response({
            "deals": [
                {
                    "dealId": d.deal_id,
                    "symbolId": d.symbol_id,
                    "volume": d.volume_lots,
                    "executionPrice": d.execution_price,
                    "side": d.side,
                    "timestampMs": d.timestamp_ms,
                    "commission": d.commission,
                    "swap": d.swap,
                    "profit": d.profit,
                }
                for d in result
            ],
        })
    except Exception as exc:
        logger.exception("deal_list failed")
        return web.json_response({"error": str(exc)}, status=500)


async def api_order_list(request: web.Request) -> web.Response:
    manager = _manager(request)
    store = _store(request)
    body = await request.json()
    account_id = int(body["account_id"])
    position_id = int(body.get("position_id", 0))
    is_live = bool(body.get("is_live", False))

    try:
        await _ensure_accounts_added(manager, store)
        await _ensure_conn(manager, is_live)
        conn = manager.get_connection(is_live)
        result = await conn.get_order_list_by_position_id(account_id, position_id)
        return web.json_response({
            "orders": [
                {
                    "orderId": o.order_id,
                    "symbolId": o.symbol_id,
                    "orderType": o.order_type,
                    "orderStatus": o.status,
                    "side": o.side,
                    "volumeLots": o.volume_lots,
                    "limitPrice": o.limit_price,
                    "stopPrice": o.stop_price,
                    "stopLoss": o.stop_loss,
                    "takeProfit": o.take_profit,
                }
                for o in result
            ],
        })
    except Exception as exc:
        logger.exception("order_list failed")
        return web.json_response({"error": str(exc)}, status=500)


# ── Execution helpers ────────────────────────────────────────────────────────


def _resolve_account_ids(
    account_ids: list[int] | str, store: accounts.AccountStore
) -> list[dict[str, Any]]:
    saved = store.list_accounts()
    if account_ids == "all":
        return saved
    wanted = {str(a) for a in account_ids}
    return [s for s in saved if str(s["accountId"]) in wanted]


async def _execute_trade(
    manager: MultiAccountSessionManager,
    store: accounts.AccountStore,
    req: TradeRequest,
) -> dict[str, Any]:
    await _ensure_accounts_added(manager, store)
    accounts_meta = _resolve_account_ids(req.account_ids, store)
    if not accounts_meta:
        return {"results": [], "error": "No matching accounts found"}

    results = []
    for meta in accounts_meta:
        account_id = int(meta["accountId"])
        is_live = bool(meta.get("live"))
        await _ensure_conn(manager, is_live)

        try:
            res = await manager.send_order(
                account_id=account_id,
                symbol_id=req.symbol_id,
                trade_side=req.trade_side,
                volume_lots=req.volume_lots,
                order_type=req.order_type,
                is_live=is_live,
                limit_price=req.limit_price,
                stop_price=req.stop_price,
                stop_loss=req.stop_loss,
                take_profit=req.take_profit,
                relative_stop_loss=req.relative_stop_loss,
                relative_take_profit=req.relative_take_profit,
                time_in_force=req.time_in_force,
                label=req.label,
                comment=req.comment,
                expiration_timestamp=req.expiration_timestamp,
                position_id=req.position_id,
                slippage_in_points=req.slippage_in_points,
                base_slippage_price=req.base_slippage_price,
                guaranteed_stop_loss=req.guaranteed_stop_loss,
                trailing_stop_loss=req.trailing_stop_loss,
                stop_trigger_method=req.stop_trigger_method,
            )
            results.append({
                "account_id": account_id,
                "success": True,
                "response_type": type(res).__name__,
                "note": "Order submitted",
            })
        except Exception as exc:
            logger.exception("Trade failed for account %s", account_id)
            results.append({
                "account_id": account_id,
                "success": False,
                "error": str(exc),
            })

    return {"results": results}


__all__ = [
    "health",
    "metrics",
    "index",
    "account_page",
    "api_connect",
    "callback",
    "api_status",
    "api_accounts_saved",
    "api_account_remove",
    "api_accounts",
    "api_data",
    "api_connect_all",
    "api_trade",
    "api_subscribe_spots",
    "api_historical_bars",
    "api_historical_ticks",
    "api_cash_flow",
    "api_symbol_categories",
    "api_assets",
    "api_expected_margin",
    "api_unrealized_pnl",
    "api_margin_calls",
    "api_deal_list",
    "api_order_list",
]
