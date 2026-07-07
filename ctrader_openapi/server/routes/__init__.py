"""REST route modules for the cTrader OpenAPI server."""

from __future__ import annotations

from ctrader_openapi.server.routes.health import health, metrics

__all__ = ["health", "metrics"]
