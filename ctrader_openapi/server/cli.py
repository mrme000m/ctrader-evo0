#!/usr/bin/env python3
"""CLI entry point for the cTrader Open API server."""

from __future__ import annotations

import argparse
import logging
import sys

from aiohttp import web

from ctrader_openapi.server.app import create_app
from ctrader_openapi.server.config import ServerConfig

try:
    import structlog

    structlog.configure(
        processors=[
            structlog.stdlib.filter_by_level,
            structlog.stdlib.add_logger_name,
            structlog.stdlib.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        context_class=dict,
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )
except ImportError:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="ctrader-server",
        description="cTrader Open API multi-account server with real-time WebSocket gateway",
    )
    parser.add_argument("--host", default="localhost", help="Bind host (default: localhost)")
    parser.add_argument("--port", type=int, default=3300, help="Bind port (default: 3300)")
    parser.add_argument("--client-id", default=None, help="cTrader App Client ID")
    parser.add_argument("--client-secret", default=None, help="cTrader App Client Secret")
    parser.add_argument(
        "--redirect-uri",
        default=None,
        help="OAuth redirect URI (must match cTrader App settings)",
    )
    parser.add_argument(
        "--token-store",
        default=None,
        help="Path to token store file (default: tokens.json or tokens.db)",
    )
    parser.add_argument(
        "--token-store-type",
        choices=["json", "encrypted_json", "sqlite"],
        default=None,
        help="Token store backend type (default: json)",
    )
    parser.add_argument(
        "--token-encryption-key",
        default=None,
        help="Encryption key for encrypted_json store (also reads CTRADER_TOKEN_ENCRYPTION_KEY)",
    )
    parser.add_argument(
        "--transport",
        choices=["tcp", "ws"],
        default="tcp",
        help="Underlying transport type (default: tcp)",
    )

    args = parser.parse_args(argv)

    cfg = ServerConfig(
        client_id=args.client_id,
        client_secret=args.client_secret,
        redirect_uri=args.redirect_uri,
        token_store_path=args.token_store,
        token_store_type=args.token_store_type,
        token_encryption_key=args.token_encryption_key,
    )
    if cfg.missing_credentials():
        print(
            "ERROR: Missing cTrader credentials.\n\n"
            "Set environment variables:\n"
            "  export CTRADER_CLIENT_ID=your_app_id\n"
            "  export CTRADER_CLIENT_SECRET=your_app_secret\n\n"
            "Or pass them as arguments:\n"
            "  ctrader-server --client-id YOUR_ID --client-secret YOUR_SECRET\n",
            file=sys.stderr,
        )
        return 1

    app = create_app(
        client_id=cfg.client_id,
        client_secret=cfg.client_secret,
        redirect_uri=cfg.redirect_uri,
        token_store_path=cfg.token_store_path,
        token_store_type=cfg.token_store_type,
        token_encryption_key=cfg.token_encryption_key,
    )

    print(f"Starting cTrader Open API server at http://{args.host}:{args.port}")
    print(f"Redirect URI (must match cTrader app): {cfg.redirect_uri}")
    print(f"Token store: {cfg.token_store_path} ({cfg.token_store_type})")
    web.run_app(app, host=args.host, port=args.port)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
