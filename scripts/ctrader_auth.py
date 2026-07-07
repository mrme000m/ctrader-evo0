#!/usr/bin/env python3
"""Headful cTrader OAuth authenticator — uses CloakBrowser.

Completes the browser-based OAuth consent flow against an already-running
server on ``http://localhost:3300`` and persists the resulting tokens to
the token store configured by the server.

Usage::

    python scripts/ctrader_auth.py username:password
    python scripts/ctrader_auth.py username password
    python scripts/ctrader_auth.py mrme000.m0 m01790476136M@
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

try:
    from cloakbrowser import launch
except ImportError:
    print("CloakBrowser required — install: pip install cloakbrowser")
    sys.exit(1)


BASE = Path(__file__).resolve().parent.parent
SERVER_URL = "http://localhost:3300"
CONNECT_PATH = "/api/connect"


def _parse_args() -> tuple[str, str]:
    raw = sys.argv[1:]
    if not raw:
        print("Usage: ctrader_auth.py username:password  OR  username password")
        sys.exit(1)

    if len(raw) == 1 and ":" in raw[0]:
        user, _, pwd = raw[0].partition(":")
        return user, pwd

    if len(raw) >= 2:
        return raw[0], raw[1]

    print("Expected: username:password  or  username password")
    sys.exit(1)


def _check_server() -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(f"{SERVER_URL}/health", timeout=5) as r:
            data = json.loads(r.read())
            return data.get("status") == "healthy"
    except Exception:
        return False


def _load_tokens() -> list[dict]:
    path = BASE / "tokens.json"
    if not path.exists():
        return []
    data = json.loads(path.read_text())
    return [
        {"account_id": aid, **meta}
        for aid, meta in data.get("accounts", {}).items()
        if aid.isdigit()
    ]


# ── entry point ──────────────────────────────────────────────────────────────


def main() -> None:
    username, password = _parse_args()

    if not _check_server():
        print(
            "Server not running. Start it first:\n"
            f"    python -m ctrader_openapi.server.cli --port 3300"
        )
        sys.exit(1)

    # Snapshot existing tokens so we can report what changed.
    before = {a["account_id"] for a in _load_tokens()}
    print(f"Server healthy — {len(before)} account(s) already saved.\n")

    connect_url = f"{SERVER_URL}{CONNECT_PATH}"
    print(f"Opening {connect_url} …\n")

    browser = launch(headless=False)
    page = browser.new_page()

    try:
        # ── Step 1: redirect to cTrader consent page ──────────────────────
        page.goto(connect_url, wait_until="networkidle")
        print(f"→  {page.url[:90]}")

        # ── Step 2: login (if needed) ─────────────────────────────────────
        if page.query_selector('input[name="id"]'):
            print("  Filling login form …")
            page.fill('input[name="id"]', username)
            page.fill('input[name="password"]', password)
            page.click('button[type="submit"]')
            page.wait_for_load_state("networkidle")
            print(f"→  {page.url[:90]}")

        # ── Step 3: consent ───────────────────────────────────────────────
        allow = page.query_selector("button#auth-btn-allow")
        if allow:
            print("  Clicking 'Allow access' …")
            allow.click()
            page.wait_for_load_state("networkidle")
            print(f"→  {page.url[:90]}")

        # ── Step 4: verify tokens were created ────────────────────────────
        page.wait_for_timeout(2000)  # allow async token write
        after = {a["account_id"] for a in _load_tokens()}
        new = after - before

        if not new:
            print("\nFAILED — no new accounts in tokens.json")
            sys.exit(1)

        print(f"\nOK — {len(new)} new account(s):")
        for entry in _load_tokens():
            if entry["account_id"] in new:
                exp = entry.get("expires_at", 0)
                remaining = (exp - time.time()) / 86400
                broker = entry.get("brokerTitle", "—")
                print(
                    f"  {entry['account_id']:>10}  {broker:<16}"
                    f"  token={entry['access_token'][:24]}…"
                    f"  expires in {remaining:.1f}d"
                )
    finally:
        browser.close()


if __name__ == "__main__":
    main()
