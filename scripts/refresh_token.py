#!/usr/bin/env python3
"""Stand-alone token refresher.

If ``tokens.json`` contains a stale token, run this script to exchange the
stored refresh token for a new access/refresh pair::

    python scripts/refresh_token.py

If the refresh itself fails (e.g. credentials rotated), you must re-authorise
via the browser by running the built-in server::

    ctrader-server
    # → open http://localhost:3300  → click "Connect"
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path

import aiohttp

BASE = Path(__file__).parent.parent
TOKEN_PATH = BASE / "tokens.json"
ENV_PATH = BASE / ".env"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"


def _env(key: str) -> str:
    if os.environ.get(key):
        return os.environ[key]
    if ENV_PATH.exists():
        for line in ENV_PATH.read_text().splitlines():
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k == key:
                return v
    return ""


async def refresh() -> None:
    client_id = _env("CTRADER_CLIENT_ID")
    client_secret = _env("CTRADER_CLIENT_SECRET")
    if not client_id or not client_secret:
        print("ERROR: Set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET in .env")
        sys.exit(1)

    if not TOKEN_PATH.exists():
        print(f"ERROR: {TOKEN_PATH} not found. Run ctrader-server first.")
        sys.exit(1)

    data = json.loads(TOKEN_PATH.read_text())
    accounts = data.get("accounts", {})
    if not accounts:
        print("ERROR: No accounts in tokens.json")
        sys.exit(1)

    for aid, meta in list(accounts.items()):
        refresh_token = meta.get("refresh_token", "")
        if not refresh_token:
            print(f"Skipping account {aid}: no refresh_token")
            continue

        params = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
        }

        async with aiohttp.ClientSession() as session:
            async with session.post(
                TOKEN_URL,
                params=params,
                headers={"Accept": "application/json", "Content-Type": "application/json"},
            ) as resp:
                body = await resp.json()
                if resp.status >= 400 or "errorCode" in body:
                    print(f"\nAccount {aid} refresh FAILED:")
                    print(json.dumps(body, indent=2))
                    print(
                        "\n→ Refresh token is revoked or credentials don't match the app."
                        "\n→ Re-authorise via the browser:  ctrader-server  →  http://localhost:3300"
                    )
                    continue

        access_token = body.get("accessToken") or body.get("access_token")
        new_refresh = body.get("refreshToken") or body.get("refresh_token", refresh_token)
        expires_in = body.get("expiresIn") or body.get("expires_in", 2_628_000)

        if not access_token:
            print(f"Account {aid}: no access_token in response")
            continue

        import time
        meta["access_token"] = access_token
        meta["refresh_token"] = new_refresh
        meta["expires_at"] = time.time() + expires_in
        print(f"Account {aid}: token refreshed (expires in {expires_in}s)")

    TOKEN_PATH.write_text(json.dumps(data, indent=2))
    print(f"\nUpdated {TOKEN_PATH}")


if __name__ == "__main__":
    asyncio.run(refresh())
