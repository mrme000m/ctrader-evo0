"""Server configuration — env-driven with constructor overrides.

This module is intentionally thin.  All heavy configuration (hosts, retry
policies, rate limits) lives in :mod:`ctrader_openapi.common.config`.  The
server layer only needs OAuth URLs and token storage paths.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

from ctrader_openapi.common.config import CTRaderConfig

logger = logging.getLogger(__name__)

DEFAULT_STATE_PATH = Path(os.getcwd()) / ".oauth_state"


def _load_env(path: Path | None = None) -> None:
    """Load a .env file into os.environ if python-dotenv is unavailable."""
    if path is None:
        path = Path(os.getcwd()) / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        # Strip optional "export " prefix that some .env files use.
        if k.startswith("export "):
            k = k[7:].strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


# Auto-load .env on first import so CTRADER_* vars are available without
# requiring the user to source the file in their shell.
_load_env()


class ServerConfig:
    """Lightweight wrapper that pulls from env / CTRaderConfig / constructor."""

    def __init__(
        self,
        client_id: str | None = None,
        client_secret: str | None = None,
        redirect_uri: str | None = None,
        token_store_path: str | Path | None = None,
        token_store_type: str | None = None,
        token_encryption_key: str | None = None,
        state_path: str | Path | None = None,
        cfg: CTRaderConfig | None = None,
    ):
        if cfg is not None:
            self.client_id = client_id or cfg.client_id
            self.client_secret = client_secret or cfg.client_secret
            self.redirect_uri = redirect_uri or cfg.redirect_uri
            self.authorize_url = cfg.authorize_url
            self.token_url = cfg.token_url
            self.spotware_profile_url = cfg.spotware_profile_url
            self.spotware_accounts_url = cfg.spotware_accounts_url
            self.scope = cfg.scope
        else:
            self.client_id = client_id or os.getenv("CTRADER_CLIENT_ID", "")
            self.client_secret = client_secret or os.getenv("CTRADER_CLIENT_SECRET", "")
            self.redirect_uri = redirect_uri or os.getenv(
                "CTRADER_REDIRECT_URI", "http://localhost:3300/callback"
            )
            self.authorize_url = os.getenv(
                "CTRADER_AUTHORIZE_URL",
                "https://id.ctrader.com/my/settings/openapi/grantingaccess/",
            )
            self.token_url = os.getenv("CTRADER_TOKEN_URL", "https://openapi.ctrader.com/apps/token")
            self.spotware_profile_url = os.getenv(
                "CTRADER_SPOTWARE_PROFILE_URL", "https://api.spotware.com/connect/profile"
            )
            self.spotware_accounts_url = os.getenv(
                "CTRADER_SPOTWARE_ACCOUNTS_URL", "https://api.spotware.com/connect/tradingaccounts"
            )
            self.scope = os.getenv("CTRADER_SCOPE", "trading")

        # Token store settings
        self.token_store_type = (token_store_type or os.getenv("CTRADER_TOKEN_STORE_TYPE", "json")).lower().strip()
        self.token_encryption_key = token_encryption_key or os.getenv("CTRADER_TOKEN_ENCRYPTION_KEY")

        default_token_path = {
            "sqlite": "tokens.db",
        }.get(self.token_store_type, "tokens.json")
        self.token_store_path = Path(
            token_store_path or os.getenv("CTRADER_TOKEN_STORE_PATH", default_token_path)
        )

        self.state_path = Path(state_path or DEFAULT_STATE_PATH)

    def missing_credentials(self) -> bool:
        return not self.client_id or not self.client_secret

    def raise_if_unconfigured(self) -> None:
        if self.missing_credentials():
            raise RuntimeError(
                "cTrader credentials missing. Set CTRADER_CLIENT_ID and "
                "CTRADER_CLIENT_SECRET environment variables, or pass them "
                "to the constructor."
            )
