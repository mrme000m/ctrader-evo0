"""REST route handlers for the dashboard and trading API."""

from __future__ import annotations

import asyncio
import logging
import random
import string
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiohttp
from aiohttp import web

from ctrader_openapi.client.connection import MultiAccountSessionManager
from ctrader_openapi.client.session import CTraderSession
from ctrader_openapi.server import accounts
from ctrader_openapi.server.config import ServerConfig
from ctrader_openapi.server.webui import _template_path

# Health and metrics endpoints have moved to ctrader_openapi.server.routes.health
# Re-export for backward compatibility.
from ctrader_openapi.server.routes.health import health, metrics  # noqa: F401

logger = logging.getLogger(__name__)

_HTML_PATH = _template_path() / "index.html"
HTML_TEMPLATE = _HTML_PATH.read_text() if _HTML_PATH.exists() else "<h1>cTrader Dashboard</h1>"


def _server_cfg(request: web.Request) -> ServerConfig:
    return request.app["server_cfg"]


def _store(request: web.Request) -> accounts.AccountStore:
    return request.app["store"]


def _manager(request: web.Request) -> MultiAccountSessionManager:
    return request.app["manager"]


# ── HTTP helpers ──────────────────────────────────────────────────────────────


async def _http_post(url: str, data: dict[str, Any]) -> dict[str, Any]:
    async with aiohttp.ClientSession() as session, session.post(url, data=data) as resp:
        body = await resp.json()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {body}")
        return body


async def _spotware_get(url: str, access_token: str) -> dict[str, Any] | None:
    try:
        async with aiohttp.ClientSession() as session:
            full = f"{url}?access_token={access_token}"
            async with session.get(full, timeout=aiohttp.ClientTimeout(total=15)) as resp:
                body = await resp.json()
                if resp.status == 200:
                    return body.get("data")
                logger.warning("Spotware HTTP %s: %s", resp.status, body)
                return None
    except Exception as exc:
        logger.warning("Spotware request failed: %s", exc)
        return None


async def _rest_get_profile(access_token: str, cfg: ServerConfig) -> dict[str, Any] | None:
    return await _spotware_get(cfg.spotware_profile_url, access_token)


async def _rest_get_accounts(access_token: str, cfg: ServerConfig) -> list[dict]:
    data = await _spotware_get(cfg.spotware_accounts_url, access_token)
    return data if isinstance(data, list) else []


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


# ── Routes ────────────────────────────────────────────────────────────────────


async def index(request: web.Request) -> web.Response:
    return web.Response(text=HTML_TEMPLATE, content_type="text/html")


async def api_connect(request: web.Request) -> web.Response:
    """Build the OAuth consent URL and redirect the browser."""
    cfg = _server_cfg(request)
    if not cfg.client_id:
        return web.json_response({"error": "Missing CTRADER_CLIENT_ID"}, status=500)
    state = "".join(random.choices(string.ascii_letters + string.digits, k=32))
    cfg.state_path.write_text(state)
    params = {
        "client_id": cfg.client_id,
        "redirect_uri": cfg.redirect_uri,
        "scope": cfg.scope,
        "product": "web",
        "state": state,
    }
    url = f"{cfg.authorize_url}?{urllib.parse.urlencode(params)}"
    raise web.HTTPFound(url)


async def callback(request: web.Request) -> web.Response:
    """Handle OAuth callback, exchange code, discover accounts, store tokens."""
    cfg = _server_cfg(request)
    code = request.query.get("code")
    state = request.query.get("state")
    error = request.query.get("error")
    if error:
        return web.Response(text=f"OAuth error: {error}", status=400)
    if not code:
        return web.Response(text="Missing authorization code", status=400)

    expected = cfg.state_path.read_text() if cfg.state_path.exists() else None
    if not expected or state != expected:
        return web.Response(text="Invalid state parameter", status=400)
    try:
        cfg.state_path.unlink()
    except Exception:
        pass

    if cfg.missing_credentials():
        return web.Response(text="Missing client credentials", status=500)

    body = await _http_post(
        cfg.token_url,
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": cfg.redirect_uri,
            "client_id": cfg.client_id,
            "client_secret": cfg.client_secret,
        },
    )
    access_token = body.get("accessToken") or body.get("access_token")
    refresh_token = body.get("refreshToken") or body.get("refresh_token", "")
    expires_at = time.time() + body.get("expiresIn", body.get("expires_in", 2_628_000))
    if not access_token:
        return web.Response(text=f"Token exchange failed: {body}", status=400)

    profile = await _rest_get_profile(access_token, cfg)
    user_id = profile.get("userId") if profile else None

    try:
        discovered = await _rest_get_accounts(access_token, cfg)
    except Exception as exc:
        logger.warning("Account discovery failed: %s", exc)
        discovered = []

    store = _store(request)
    if not discovered:
        store.upsert_account(
            account_id="unknown",
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
            brokerName="Unknown (discovery failed)",
        )
        raise web.HTTPFound("/?added=1&failed_discovery=1")

    for acc in discovered:
        store.upsert_account(
            account_id=acc["accountId"],
            access_token=access_token,
            refresh_token=refresh_token,
            expires_at=expires_at,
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
            userId=user_id,
        )

    raise web.HTTPFound(f"/?added=1&accounts={len(discovered)}")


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
    cfg = _server_cfg(request)
    body = await request.json()
    account_id = body.get("account_id")
    if not account_id:
        return web.json_response({"error": "Missing account_id"}, status=400)
    record = _store(request).get_account(account_id)
    if not record:
        return web.json_response({"error": "Account not found"}, status=404)
    try:
        result = await _rest_get_accounts(record["access_token"], cfg)
        return web.json_response({"accounts": result})
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=500)


async def api_data(request: web.Request) -> web.Response:
    body = await request.json()
    account_id = body.get("account_id")
    is_live = bool(body.get("is_live", False))
    if not account_id:
        return web.json_response({"error": "Missing account_id"}, status=400)

    cfg = _server_cfg(request)
    record = _store(request).get_account(account_id)
    if not record:
        return web.json_response({"error": "Account not found"}, status=404)

    try:
        data = await _fetch_account_data(record, int(account_id), is_live, cfg)
        return web.json_response(data)
    except Exception as exc:
        logger.exception("fetch_account_data failed")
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


async def _ensure_conn(manager: MultiAccountSessionManager, is_live: bool) -> None:
    conn = manager.get_connection(is_live)
    if not conn.is_connected:
        await conn.connect()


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


# ── New query endpoints ──────────────────────────────────────────────────────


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
                {
                    "id": getattr(c, "id", None),
                    "name": getattr(c, "name", None),
                }
                for c in getattr(result, "symbolCategory", [])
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
                    "assetId": getattr(a, "assetId", None),
                    "name": getattr(a, "name", None),
                    "displayName": getattr(a, "displayName", None),
                }
                for a in getattr(result, "asset", [])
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
                    "symbolId": getattr(m, "symbolId", None),
                    "margin": getattr(m, "margin", 0),
                }
                for m in getattr(result, "margin", [])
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
                    "positionId": getattr(p, "positionId", None),
                    "netUnrealizedPnL": getattr(p, "netUnrealizedPnL", 0),
                    "grossUnrealizedPnL": getattr(p, "grossUnrealizedPnL", 0),
                }
                for p in getattr(result, "positionUnrealizedPnL", [])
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
                    "dealId": getattr(d, "dealId", None),
                    "symbolId": getattr(d, "symbolId", None),
                    "volume": getattr(d, "volume", 0),
                    "executionPrice": getattr(d, "executionPrice", 0),
                }
                for d in getattr(result, "deal", [])
            ],
            "hasMore": getattr(result, "hasMore", False),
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
                    "orderId": getattr(o, "orderId", None),
                    "symbolId": getattr(o, "symbolId", None),
                    "orderType": getattr(o, "orderType", None),
                    "orderStatus": getattr(o, "orderStatus", None),
                }
                for o in getattr(result, "order", [])
            ],
            "hasMore": getattr(result, "hasMore", False),
        })
    except Exception as exc:
        logger.exception("order_list failed")
        return web.json_response({"error": str(exc)}, status=500)


# ── Execution helpers ─────────────────────────────────────────────────────────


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


# ── Account snapshot helpers ──────────────────────────────────────────────────


async def _fetch_account_data(
    record: dict[str, Any],
    account_id: int,
    use_live: bool,
    cfg: ServerConfig,
) -> dict[str, Any]:
    cid = cfg.client_id
    csec = cfg.client_secret
    if not cid or not csec:
        raise RuntimeError("Missing client credentials")

    session = CTraderSession(
        client_id=cid,
        client_secret=csec,
        access_token=record["access_token"],
        refresh_token=record.get("refresh_token", ""),
        account_id=account_id,
        use_live=use_live,
        expires_at=record.get("expires_at", 0),
    )
    try:
        await session.start()
        actual_id = session.account_id

        trader_res = await session.protocol.get_trader(actual_id)
        trader = getattr(trader_res, "trader", None)
        money_digits = getattr(trader, "moneyDigits", 2) or 2
        divisor = 10 ** money_digits
        balance = getattr(trader, "balance", 0) / divisor

        rec_res = await session.protocol.reconcile(actual_id)

        pnl_res = await session.protocol.get_unrealized_pnl(actual_id)
        total_pnl = sum(
            (getattr(item, "netUnrealizedPnL", getattr(item, "grossUnrealizedPnL", 0)) or 0) / divisor
            for item in list(getattr(pnl_res, "positionUnrealizedPnL", []))
        )

        now_ms = int(time.time() * 1000)
        day_ago_ms = now_ms - 24 * 60 * 60 * 1000
        orders_res = await session.protocol.send_request(
            "ProtoOAOrderListReq",
            ctidTraderAccountId=actual_id,
            fromTimestamp=day_ago_ms,
            toTimestamp=now_ms,
        )
        deals_res = await session.protocol.send_request(
            "ProtoOADealListReq",
            ctidTraderAccountId=actual_id,
            fromTimestamp=day_ago_ms,
            toTimestamp=now_ms,
            maxRows=1000,
        )

        def sym_name(sym_id: int | None) -> str:
            if sym_id is None:
                return "—"
            info = session.market_data.get_symbol(sym_id)
            return info.name if info else f"ID:{sym_id}"

        positions = []
        for pos in list(getattr(rec_res, "position", [])):
            td = getattr(pos, "tradeData", None)
            positions.append({
                "position_id": getattr(pos, "positionId", None),
                "symbol": sym_name(getattr(td, "symbolId", None)) if td else "—",
                "side": _side_name(getattr(td, "tradeSide", 0)) if td else "—",
                "volume_lots": _vol_lots(td, session.market_data) if td else 0.0,
                "open_price": getattr(pos, "price", 0) or None,
                "stop_loss": _price(getattr(pos, "stopLoss", 0), divisor),
                "take_profit": _price(getattr(pos, "takeProfit", 0), divisor),
                "swap": getattr(pos, "swap", 0) / divisor,
                "commission": getattr(pos, "commission", 0) / divisor,
                "used_margin": getattr(pos, "usedMargin", 0) / divisor,
            })

        pending_orders = []
        for order in list(getattr(rec_res, "order", [])):
            td = getattr(order, "tradeData", None)
            if getattr(order, "orderStatus", 0) != 1:
                continue
            pending_orders.append({
                "order_id": getattr(order, "orderId", None),
                "symbol": sym_name(getattr(td, "symbolId", None)) if td else "—",
                "side": _side_name(getattr(td, "tradeSide", 0)) if td else "—",
                "volume_lots": _vol_lots(td, session.market_data) if td else 0.0,
                "order_type": _order_type_name(getattr(order, "orderType", 0)),
                "limit_price": _price(getattr(order, "limitPrice", 0), divisor),
                "stop_price": _price(getattr(order, "stopPrice", 0), divisor),
                "stop_loss": _price(getattr(order, "stopLoss", 0), divisor),
                "take_profit": _price(getattr(order, "takeProfit", 0), divisor),
            })

        return {
            "account_id": actual_id,
            "environment": "live" if use_live else "demo",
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
                _fmt_order(o, session.market_data, divisor)
                for o in list(getattr(orders_res, "order", []))
            ],
            "deals_24h": [
                _fmt_deal(d, session.market_data, divisor)
                for d in list(getattr(deals_res, "deal", []))
            ],
        }
    finally:
        await session.stop()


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
        return raw / 100 / 100_000
    info = market_data.get_symbol(sym_id)
    lot_size = info.lot_size if info and info.lot_size else 100_000
    return raw / 100 / lot_size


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


__all__ = [
    "health",
    "metrics",
    "index",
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
