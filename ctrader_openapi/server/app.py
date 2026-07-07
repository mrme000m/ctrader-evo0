"""aiohttp application factory.

Wires the multi-account session manager, WebSocket event gateway, REST routes,
and static dashboard together.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from aiohttp import web

from ctrader_openapi.client.connection import MultiAccountSessionManager
from ctrader_openapi.server import accounts, gateway, rest
from ctrader_openapi.server.config import ServerConfig
from ctrader_openapi.server.webui import _static_path

if TYPE_CHECKING:
    from ctrader_openapi.common.config import CTRaderConfig


def create_app(
    client_id: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
    token_store_path: str | Path | None = None,
    token_store_type: str | None = None,
    token_encryption_key: str | None = None,
    cfg: CTRaderConfig | None = None,
) -> web.Application:
    """Create and configure the aiohttp application.

    Parameters
    ----------
    client_id:
        cTrader App Client ID. Falls back to ``CTRADER_CLIENT_ID`` env var.
    client_secret:
        cTrader App Client Secret. Falls back to ``CTRADER_CLIENT_SECRET`` env var.
    redirect_uri:
        OAuth redirect URI registered in the cTrader App web interface.
    token_store_path:
        Path to the token store file (default depends on *token_store_type*).
    token_store_type:
        ``"json"`` | ``"encrypted_json"`` | ``"sqlite"``. Falls back to env var.
    token_encryption_key:
        Required when *token_store_type* is ``"encrypted_json"``.
    cfg:
        Optional ``CTRaderConfig`` loaded from env/file/code.  When provided,
        ``client_id`` / ``client_secret`` / ``redirect_uri`` are pulled from it.

    Returns
    -------
    web.Application
        Configured aiohttp application ready to run.
    """
    server_cfg = ServerConfig(
        client_id=client_id,
        client_secret=client_secret,
        redirect_uri=redirect_uri,
        token_store_path=token_store_path,
        token_store_type=token_store_type,
        token_encryption_key=token_encryption_key,
        cfg=cfg,
    )
    server_cfg.raise_if_unconfigured()

    cid = server_cfg.client_id
    csec = server_cfg.client_secret

    app = web.Application()

    # Static assets and HTML template.
    static_dir = _static_path()
    if static_dir.exists():
        app.router.add_static("/static/", static_dir, name="static")

    # Shared server state.
    store = accounts.AccountStore(path=server_cfg.token_store_path)
    manager = MultiAccountSessionManager(
        client_id=cid,
        client_secret=csec,
        transport_type="tcp" if cfg is None else cfg.transport.type,
    )
    ws_gateway = gateway.EventGateway(manager, store)
    app["store"] = store
    app["manager"] = manager
    app["gateway"] = ws_gateway
    app["server_cfg"] = server_cfg

    # REST routes.
    app.router.add_get("/", rest.index)
    app.router.add_get("/health", rest.health)
    app.router.add_get("/metrics", rest.metrics)
    app.router.add_get("/api/connect", rest.api_connect)
    app.router.add_get("/callback", rest.callback)
    app.router.add_get("/api/status", rest.api_status)
    app.router.add_get("/api/accounts-saved", rest.api_accounts_saved)
    app.router.add_delete("/api/accounts/{account_id}", rest.api_account_remove)
    app.router.add_post("/api/accounts", rest.api_accounts)
    app.router.add_post("/api/data", rest.api_data)
    app.router.add_post("/api/connect-all", rest.api_connect_all)
    app.router.add_post("/api/trade", rest.api_trade)
    app.router.add_post("/api/subscribe-spots", rest.api_subscribe_spots)
    app.router.add_post("/api/historical-bars", rest.api_historical_bars)
    app.router.add_post("/api/historical-ticks", rest.api_historical_ticks)
    app.router.add_post("/api/cash-flow", rest.api_cash_flow)
    app.router.add_post("/api/symbol-categories", rest.api_symbol_categories)
    app.router.add_post("/api/assets", rest.api_assets)
    app.router.add_post("/api/expected-margin", rest.api_expected_margin)
    app.router.add_post("/api/unrealized-pnl", rest.api_unrealized_pnl)
    app.router.add_post("/api/margin-calls", rest.api_margin_calls)
    app.router.add_post("/api/deal-list", rest.api_deal_list)
    app.router.add_post("/api/order-list", rest.api_order_list)
    app.router.add_get("/ws/events", ws_gateway.handle)

    # Background lifecycle.
    async def _start_background(_app: web.Application) -> None:
        await ws_gateway.start()

    async def _cleanup_background(_app: web.Application) -> None:
        await ws_gateway.stop()
        await manager.disconnect_all()

    app.on_startup.append(_start_background)
    app.on_cleanup.append(_cleanup_background)

    return app
