"""Global constants for cTrader Open API endpoints and operational limits.

All values are taken from the official cTrader Open API documentation and
Perplexity-verified best practices for production use.
"""

from __future__ import annotations

# ── Network endpoints ─────────────────────────────────────────────────────────

DEMO_HOST = "demo.ctraderapi.com"
LIVE_HOST = "live.ctraderapi.com"

# Protobuf native protocol (TLS TCP or WebSocket with binary subprotocol).
PORT = 5035

# WebSocket port for the protobuf-over-WebSocket transport.  Despite the
# historical name, frames are binary protobuf (not JSON).  cTrader exposes
# both TLS-TCP (5035) and WSS (5036) for the same protobuf protocol.
PROTOCOL_JSON_PORT = 5036

DEMO_WS_URL = f"wss://{DEMO_HOST}:{PROTOCOL_JSON_PORT}"
LIVE_WS_URL = f"wss://{LIVE_HOST}:{PROTOCOL_JSON_PORT}"

# ── OAuth / REST endpoints ────────────────────────────────────────────────────
#
# TWO DISTINCT AUTH SYSTEMS — do not confuse them:
#
# 1. cTrader Open API OAuth (TOKEN_URL)
#    Issues tokens consumed by the protobuf TCP protocol
#    (ProtoOAApplicationAuthReq / ProtoOAAccountAuthReq).
#    Token lifecycle: exchange auth code → access_token + refresh_token
#    → use on TCP → refresh via POST when expired.
#
# 2. Spotware Connect REST (SPOTWARE_*_URL)
#    Accepts the SAME access_token immediately after OAuth exchange to
#    discover trading accounts and profile data.  These are REST endpoints
#    that happen to share the same token format, but they are NOT the same
#    auth system.  A token that works for TCP may be rejected by the REST
#    endpoints after the initial OAuth window.

TOKEN_URL = "https://openapi.ctrader.com/apps/token"
SPOTWARE_PROFILE_URL = "https://api.spotware.com/connect/profile"
SPOTWARE_ACCOUNTS_URL = "https://api.spotware.com/connect/tradingaccounts"

REDIRECT_URI_DEFAULT = "http://localhost:3300/callback"

# ── Operational thresholds ────────────────────────────────────────────────────

# Server drops idle connections after ~10s; heartbeat more aggressively.
HEARTBEAT_INTERVAL_SECONDS = 8.0

# Per-connection rate limits documented by Spotware.
NON_HISTORICAL_REQUESTS_PER_SECOND = 50.0
HISTORICAL_REQUESTS_PER_SECOND = 5.0

# Trading throughput: the algo limit is ~500 orders/min (~8.3/s).  We leave
# headroom so reconnect bursts and non-order requests still fit under the
# 50 req/s global cap.
ORDER_REQUESTS_PER_SECOND = 7.0

# Exponential backoff for transport reconnect.
MAX_RECONNECT_DELAY_SECONDS = 60.0

# ── Encoding factors ──────────────────────────────────────────────────────────

# Spot prices, depth prices, and relative protection distances are scaled by
# 100_000 in the protobuf layer (5-decimal fixed precision).
PRICE_SCALE = 100_000

# Volume fields (position volume, order volume, lot size, min/step volume) are
# scaled by 100 in the protobuf layer (hundredths of a unit).
VOLUME_SCALE = 100
