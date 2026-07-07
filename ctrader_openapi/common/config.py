"""Centralized, validated configuration for the cTrader Open API client.

Supports loading from environment variables, a Python dict, or a JSON/YAML file.
All fields have sensible production defaults derived from the official docs.
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


def _load_env(path: Path | None = None) -> None:
    """Load a .env file into os.environ (no external deps)."""
    if path is None:
        path = Path(os.getcwd()) / ".env"
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k.startswith("export "):
            k = k[7:].strip()
        v = v.strip().strip('"').strip("'")
        if k and k not in os.environ:
            os.environ[k] = v


# Auto-load .env on first import so CTRADER_* vars work without sourcing.
_load_env()


@dataclass(frozen=True, slots=True)
class RateLimitConfig:
    """Per-category token-bucket settings.

    The official limits are:
    * Non-historical requests: 50 / sec
    * Historical requests: 5 / sec
    * Order requests: ~8.3 / sec (500 / min algo limit)
    We default slightly conservatively to leave headroom.
    """

    order_rate: float = 7.0          # orders per second
    order_capacity: float = 10.0
    non_historical_rate: float = 40.0
    non_historical_capacity: float = 50.0
    historical_rate: float = 4.0
    historical_capacity: float = 5.0


@dataclass(frozen=True, slots=True)
class TransportConfig:
    """Transport-layer settings."""

    type: str = "tcp"                # "tcp" or "ws"
    heartbeat_interval_seconds: float = 8.0
    max_reconnect_delay_seconds: float = 60.0
    tcp_port: int = 5035
    ws_port: int = 5036
    request_timeout_seconds: float = 30.0
    connect_timeout_seconds: float = 10.0


@dataclass(frozen=True, slots=True)
class RetryConfig:
    """Reconnection and retry policies."""

    max_retries: int = 5
    base_delay_seconds: float = 1.0
    max_delay_seconds: float = 60.0
    exponential_base: float = 2.0


@dataclass(frozen=True, slots=True)
class LoggingConfig:
    """Logging verbosity and optional structured output."""

    level: str = "INFO"
    log_requests: bool = False
    log_responses: bool = False
    log_heartbeats: bool = False


@dataclass(frozen=True, slots=True)
class CTRaderConfig:
    """Complete client configuration.

    Create via :meth:`from_env`, :meth:`from_dict`, or by instantiating directly.

    Example::

        cfg = CTRaderConfig.from_env()
        # override a single field
        cfg = CTRaderConfig.from_env(transport=TransportConfig(request_timeout_seconds=60))
    """

    client_id: str = ""
    client_secret: str = ""
    demo_host: str = "demo.ctraderapi.com"
    live_host: str = "live.ctraderapi.com"
    # ------------------------------------------------------------------
    # cTrader Open API OAuth (NOT Spotware Connect)
    # These tokens are used for protobuf TCP auth
    # (ProtoOAApplicationAuthReq / ProtoOAAccountAuthReq).
    # ------------------------------------------------------------------
    token_url: str = "https://openapi.ctrader.com/apps/token"
    redirect_uri: str = "http://localhost:3300/callback"
    authorize_url: str = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
    # ------------------------------------------------------------------
    # Spotware Connect REST (account discovery during OAuth callback ONLY)
    # These accept the same access_token right after OAuth exchange
    # but may reject it later — do NOT use for token validation.
    # ------------------------------------------------------------------
    spotware_profile_url: str = "https://api.spotware.com/connect/profile"
    spotware_accounts_url: str = "https://api.spotware.com/connect/tradingaccounts"
    scope: str = "trading"
    transport: TransportConfig = field(default_factory=TransportConfig)
    rate_limits: RateLimitConfig = field(default_factory=RateLimitConfig)
    retry: RetryConfig = field(default_factory=RetryConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)

    # ── Factory methods ──────────────────────────────────────────────────────

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> CTRaderConfig:
        """Build from a flat or nested dict (e.g. loaded JSON)."""
        flat = dict(data)
        nested: dict[str, Any] = {}

        # Pull out nested dataclass keys first so they don't pollute the flat map.
        for section in ("transport", "rate_limits", "retry", "logging"):
            if section in flat and isinstance(flat[section], dict):
                nested[section] = flat.pop(section)

        # Build nested configs from remaining flat keys (e.g. transport_type).
        def _pop_section(prefix: str, klass: type) -> Any:
            section_data = nested.get(prefix, {})
            for f in fields(klass):
                key = f"{prefix}_{f.name}" if prefix != "rate_limits" else f"rate_limit_{f.name}"
                if key in flat:
                    section_data[f.name] = flat.pop(key)
            return klass(**section_data)

        transport = _pop_section("transport", TransportConfig)
        rate_limits = _pop_section("rate_limits", RateLimitConfig)
        retry = _pop_section("retry", RetryConfig)
        logging_cfg = _pop_section("logging", LoggingConfig)

        return cls(
            **flat,
            transport=transport,
            rate_limits=rate_limits,
            retry=retry,
            logging=logging_cfg,
        )

    @classmethod
    def from_env(cls, prefix: str = "CTRADER_") -> CTRaderConfig:
        """Load from environment variables.

        Nested fields use ``__`` as separator, e.g. ``CTRADER_TRANSPORT__TYPE=tcp``.
        """
        data: dict[str, Any] = {}
        for key, value in os.environ.items():
            if not key.startswith(prefix):
                continue
            stripped = key[len(prefix) :]
            if "__" in stripped:
                section, field_name = stripped.split("__", 1)
                data.setdefault(section.lower(), {})[field_name.lower()] = _coerce(value)
            else:
                data[stripped.lower()] = _coerce(value)
        return cls.from_dict(data)

    @classmethod
    def from_file(cls, path: str | Path) -> CTRaderConfig:
        """Load from JSON or YAML file."""
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"Config file not found: {p}")
        raw = p.read_text()
        if p.suffix in (".yaml", ".yml"):
            try:
                import yaml
            except ImportError as exc:
                raise RuntimeError("PyYAML is required for YAML config files") from exc
            data = yaml.safe_load(raw)
        else:
            data = json.loads(raw)
        return cls.from_dict(data)

    # ── Validation ───────────────────────────────────────────────────────────

    def validate(self) -> None:
        """Raise ``ValueError`` if required credentials are missing."""
        if not self.client_id:
            raise ValueError("client_id is required (set CTRADER_CLIENT_ID)")
        if not self.client_secret:
            raise ValueError("client_secret is required (set CTRADER_CLIENT_SECRET)")

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def apply_logging(self) -> None:
        """Apply the configured log level to the root logger."""
        level = getattr(logging, self.logging.level.upper(), logging.INFO)
        logging.getLogger().setLevel(level)


def _coerce(value: str) -> Any:
    """Best-effort type coercion for env strings."""
    lower = value.lower()
    if lower in ("true", "1", "yes"):
        return True
    if lower in ("false", "0", "no"):
        return False
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        pass
    return value
