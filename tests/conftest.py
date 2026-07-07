"""Shared pytest fixtures for integration tests.

All integration tests connect to **live demo cTrader servers** using the
credentials and tokens stored in ``tokens.json``.  Tests are tagged with
``@pytest.mark.integration`` so they can be skipped via::

    pytest -m 'not integration'
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

# ── Load demo credentials ────────────────────────────────────────────────────

_TOKEN_PATH = Path(__file__).parent.parent / "tokens.json"
_ENV_PATH = Path(__file__).parent.parent / ".env"


def _load_tokens() -> dict:
    if _TOKEN_PATH.exists():
        return json.loads(_TOKEN_PATH.read_text())
    return {}


def _load_env() -> dict:
    """Simple .env parser (no external deps)."""
    vals: dict[str, str] = {}
    if _ENV_PATH.exists():
        for line in _ENV_PATH.read_text().splitlines():
            line = line.strip()
            if line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            vals[k] = v
    return vals


def _credential(name: str, env: dict) -> str:
    return os.environ.get(name) or env.get(name, "")


TOKENS = _load_tokens()
ENV = _load_env()

CLIENT_ID = _credential("CTRADER_CLIENT_ID", ENV)
CLIENT_SECRET = _credential("CTRADER_CLIENT_SECRET", ENV)

_ACCOUNTS = TOKENS.get("accounts", {})

_DEFAULT_DEMO_ACCOUNT = 46659639
if str(_DEFAULT_DEMO_ACCOUNT) in _ACCOUNTS:
    DEMO_ACCOUNT_ID = _DEFAULT_DEMO_ACCOUNT
elif _ACCOUNTS:
    DEMO_ACCOUNT_ID = int(next(iter(_ACCOUNTS)))
else:
    DEMO_ACCOUNT_ID = 0

DEMO_ACCESS_TOKEN = _ACCOUNTS.get(str(DEMO_ACCOUNT_ID), {}).get("access_token", "")
DEMO_REFRESH_TOKEN = _ACCOUNTS.get(str(DEMO_ACCOUNT_ID), {}).get("refresh_token", "")
DEMO_EXPIRES_AT = _ACCOUNTS.get(str(DEMO_ACCOUNT_ID), {}).get("expires_at", 0.0)

# ── Token health check ───────────────────────────────────────────────────────

import time as _time

_token_cache_result: bool | None = None


def _get_live_token() -> tuple[int, str]:
    """Re-read tokens.json to pick up refreshed tokens from disk."""
    tokens = _load_tokens()
    accounts = tokens.get("accounts", {})
    default_id = 46659639
    if str(default_id) in accounts:
        account_id = default_id
    else:
        account_id = int(next(iter(accounts))) if accounts else 0
    access_token = accounts.get(str(account_id), {}).get("access_token", "")
    return account_id, access_token


def _token_expired() -> bool:
    """Check locally whether the stored token has expired."""
    tokens = _load_tokens()
    accounts = tokens.get("accounts", {})
    account_id, _ = _get_live_token()
    if not account_id:
        return True
    expires_at = accounts.get(str(account_id), {}).get("expires_at", 0)
    return _time.time() >= expires_at


async def _check_token() -> bool:
    """Verify the access token is usable.

    The tokens stored in tokens.json are cTrader Open API protobuf-level
    access tokens — they are NOT Spotware Connect REST tokens.  The old
    Spotware profile endpoint check was always failing because these are
    different token types.

    Instead:
    1. If ``expires_at`` is in the future, assume the token is valid (no I/O).
    2. If expired, try to refresh via the cTrader token endpoint.
    3. On successful refresh, persist the new tokens back to tokens.json.
    """
    global _token_cache_result

    if _token_cache_result is not None:
        return _token_cache_result

    account_id, access_token = _get_live_token()
    if not account_id or not access_token:
        _token_cache_result = False
        print("\n[TOKEN CHECK FAILED] No account or token found in tokens.json")
        return False

    if not _token_expired():
        _token_cache_result = True
        return True

    account_id, _ = _get_live_token()
    tokens = _load_tokens()
    accounts = tokens.get("accounts", {})
    record = accounts.get(str(account_id), {})
    refresh_token = record.get("refresh_token", "")

    if not refresh_token:
        _token_cache_result = False
        print("\n[TOKEN CHECK FAILED] Token expired and no refresh_token available")
        return False

    try:
        import aiohttp

        params = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
        }
        async with aiohttp.ClientSession() as session, session.post(
            "https://openapi.ctrader.com/apps/token",
            params=params,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            timeout=aiohttp.ClientTimeout(total=15),
        ) as resp:
            body = await resp.json()
            if resp.status >= 400:
                _token_cache_result = False
                print(f"\n[TOKEN CHECK FAILED] Refresh HTTP {resp.status}: {body}")
                return False

        new_access = body.get("accessToken") or body.get("access_token")
        new_refresh = body.get("refreshToken") or body.get("refresh_token", refresh_token)
        expires_in = body.get("expiresIn") or body.get("expires_in", 2_628_000)
        new_expires_at = _time.time() + expires_in

        if not new_access:
            _token_cache_result = False
            print(f"\n[TOKEN CHECK FAILED] Refresh response missing access_token: {body}")
            return False

        for acc_id in accounts:
            accounts[acc_id]["access_token"] = new_access
            accounts[acc_id]["refresh_token"] = new_refresh
            accounts[acc_id]["expires_at"] = new_expires_at

        tokens["accounts"] = accounts
        _TOKEN_PATH.write_text(json.dumps(tokens, indent=2))
        print(f"\n[TOKEN REFRESHED] New expiry: {_time.ctime(new_expires_at)}")

        _token_cache_result = True

    except Exception as exc:
        _token_cache_result = False
        print(f"\n[TOKEN CHECK FAILED] {type(exc).__name__}: {exc}")

    return _token_cache_result


# ── Session-scoped fixtures ──────────────────────────────────────────────────

@pytest.fixture(scope="session")
def client_id() -> str:
    return CLIENT_ID


@pytest.fixture(scope="session")
def client_secret() -> str:
    return CLIENT_SECRET


@pytest.fixture(scope="session")
def demo_account_id() -> int:
    account_id, _ = _get_live_token()
    return account_id


@pytest.fixture(scope="session")
def demo_access_token() -> str:
    _, token = _get_live_token()
    return token


@pytest.fixture(scope="session")
def demo_refresh_token() -> str:
    tokens = _load_tokens()
    accounts = tokens.get("accounts", {})
    account_id = int(next(iter(accounts))) if accounts else 0
    return accounts.get(str(account_id), {}).get("refresh_token", "")


@pytest.fixture(scope="session")
def demo_expires_at() -> float:
    tokens = _load_tokens()
    accounts = tokens.get("accounts", {})
    account_id = int(next(iter(accounts))) if accounts else 0
    return accounts.get(str(account_id), {}).get("expires_at", 0.0)


@pytest.fixture(scope="session")
async def _require_valid_token():
    """Validate the demo access token before any integration fixture uses it.

    Only called when the ``hub`` fixture (or any fixture that depends on it)
    is actually requested by a collected test.
    """
    ok = await _check_token()
    if not ok:
        pytest.skip(
            "Skipping integration tests: the demo access token in tokens.json is invalid.\n"
            "Run the auth flow to get a new token:\n"
            "  1. Start the server:  python -m ctrader_openapi.server.cli\n"
            "  2. Open http://localhost:3300 and click Connect\n"
            "  3. After OAuth callback, tokens.json will be updated.\n"
        )


@pytest.fixture(scope="session")
async def hub(
    _require_valid_token, client_id, client_secret, demo_account_id, demo_access_token
):
    """Single shared TCP connection for ALL integration tests.

    Both ``hub`` and ``session`` fixtures reuse the same underlying
    ``MultiAccountConnection`` so that the entire test run only creates
    **one** TLS connection to the demo server.
    """
    from ctrader_openapi import CTraderHub

    h = CTraderHub(client_id=client_id, client_secret=client_secret)
    await h.add_account(demo_account_id, demo_access_token, is_live=False)
    await h.connect_all()
    yield h
    await h.disconnect_all()


@pytest.fixture(scope="session")
async def session(hub):
    """Return the **single** demo connection wrapped by ``hub``.

    Tests that expect a ``CTraderSession`` interface (``protocol``,
    ``market_data``, ``execution``) get those attributes from the shared
    ``MultiAccountConnection`` instead, eliminating extra TCP handshakes.
    """
    return hub.demo
