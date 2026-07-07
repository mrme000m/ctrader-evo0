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
DEMO_ACCOUNT_ID = int(next(iter(_ACCOUNTS))) if _ACCOUNTS else 0
DEMO_ACCESS_TOKEN = _ACCOUNTS.get(str(DEMO_ACCOUNT_ID), {}).get("access_token", "")
DEMO_REFRESH_TOKEN = _ACCOUNTS.get(str(DEMO_ACCOUNT_ID), {}).get("refresh_token", "")
DEMO_EXPIRES_AT = _ACCOUNTS.get(str(DEMO_ACCOUNT_ID), {}).get("expires_at", 0.0)

# NOTE: We do NOT module-skip here.  Missing credentials cause integration
# tests to be skipped individually by the _require_valid_token fixture.

# ── Token health check ───────────────────────────────────────────────────────

# Cache key: tuple of (account_id, access_token) so that updating tokens.json
# automatically invalidates the cache and triggers a fresh connection test.
_token_cache_key: tuple[int, str] | None = None
_token_cache_result: bool | None = None


def _get_live_token() -> tuple[int, str]:
    """Re-read tokens.json to pick up refreshed tokens from disk."""
    tokens = _load_tokens()
    accounts = tokens.get("accounts", {})
    account_id = int(next(iter(accounts))) if accounts else 0
    access_token = accounts.get(str(account_id), {}).get("access_token", "")
    return account_id, access_token


async def _check_token() -> bool:
    """Quickly verify the access token by attempting app+account auth.

    Caches the result per token so that updating ``tokens.json`` on disk
    automatically triggers a re-check on the next test run.
    """
    global _token_cache_key, _token_cache_result

    account_id, access_token = _get_live_token()
    cache_key = (account_id, access_token)

    if _token_cache_key == cache_key and _token_cache_result is not None:
        return _token_cache_result

    from ctrader_openapi.client.protocol import CTraderProtocolClient
    from ctrader_openapi.client.transport import make_transport

    async def on_frame(raw: bytes) -> None:
        await proto.on_frame(raw)

    transport = make_transport("tcp", False, on_frame, lambda: None)
    proto = CTraderProtocolClient(transport, CLIENT_ID, CLIENT_SECRET)
    try:
        await transport.connect()
        await proto.start()
        await proto.authenticate_app()
        await proto.authorize_account(account_id, access_token)
        _token_cache_key = cache_key
        _token_cache_result = True
    except Exception as exc:
        print(f"\n[TOKEN CHECK FAILED] {exc}")
        _token_cache_key = cache_key
        _token_cache_result = False
    finally:
        try:
            await proto.stop()
            await transport.close()
        except Exception:
            pass
    return _token_cache_result


# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(scope="session")
def client_id() -> str:
    return CLIENT_ID


@pytest.fixture(scope="session")
def client_secret() -> str:
    return CLIENT_SECRET


@pytest.fixture(scope="session")
def demo_account_id() -> int:
    # Re-read from disk in case tokens.json was refreshed after import.
    account_id, _ = _get_live_token()
    return account_id


@pytest.fixture(scope="session")
def demo_access_token() -> str:
    # Re-read from disk in case tokens.json was refreshed after import.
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


@pytest.fixture(autouse=True)
async def _require_valid_token(request):
    """Fail fast with a clear message when the stored token is invalid.

    Only applies to tests marked ``integration``.
    """
    if not request.node.get_closest_marker("integration"):
        return
    ok = await _check_token()
    if not ok:
        pytest.skip(
            "Skipping integration tests: the demo access token in tokens.json is invalid.\n"
            "Run the auth flow to get a new token:\n"
            "  1. Start the server:  python -m ctrader_openapi.server.cli\n"
            "  2. Open http://localhost:3300 and click Connect\n"
            "  3. After OAuth callback, tokens.json will be updated.\n"
        )


@pytest.fixture
async def hub(client_id, client_secret, demo_account_id, demo_access_token):
    """Yield a connected ``CTraderHub`` for demo trading."""
    from ctrader_openapi import CTraderHub

    h = CTraderHub(client_id=client_id, client_secret=client_secret)
    await h.add_account(demo_account_id, demo_access_token, is_live=False)
    await h.connect_all()
    yield h
    await h.disconnect_all()


@pytest.fixture
async def session(client_id, client_secret, demo_account_id, demo_access_token, demo_refresh_token, demo_expires_at):
    """Yield a connected ``CTraderSession`` for a single demo account."""
    from ctrader_openapi.client.session import CTraderSession

    s = CTraderSession(
        client_id=client_id,
        client_secret=client_secret,
        access_token=demo_access_token,
        refresh_token=demo_refresh_token,
        account_id=demo_account_id,
        expires_at=demo_expires_at,
        use_live=False,
    )
    await s.start()
    yield s
    await s.stop()
