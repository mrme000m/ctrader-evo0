#!/usr/bin/env python3
"""Minimal example: embed the cTrader server in your own application."""

from __future__ import annotations

import logging

from aiohttp import web

from ctrader_openapi.server import create_app

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)


def main() -> None:
    """Run the cTrader Open API server."""
    app = create_app()
    print("Starting cTrader Open API server at http://localhost:3300")
    print("Redirect URI: http://localhost:3300/callback")
    web.run_app(app, host="localhost", port=3300)


if __name__ == "__main__":
    main()
