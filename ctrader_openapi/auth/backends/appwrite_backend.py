"""Appwrite-hosted auth backends using TablesDB and Appwrite Auth.

Requires an existing Appwrite project with the following TablesDB tables
created (columns detailed per-store class docstrings):

* ``linked_accounts`` — one row per cTrader account link
* ``user_config`` — one row per user
* ``account_state`` — one row per (user, account) pair

Appwrite Auth handles user registration/login/session — these backends
only validate JWTs and manage the non-auth tables.

All methods take an **appwrite_client** (an :class:`appwrite.Client` instance
configured with the project endpoint and API key / JWT).  The factory in
:mod:`~ctrader_openapi.auth.registry` builds and injects the client
automatically.
"""

from __future__ import annotations

import json
import logging
import time

from ctrader_openapi.auth.common import (
    AccountPreference,
    AuthBackend,
    ConfigStore,
    LinkedAccount,
    LinkStore,
    StateStore,
    UserConfig,
    UserIdentity,
)
from ctrader_openapi.auth.exceptions import (
    AuthenticationFailed,
    BackendUnavailable,
)

logger = logging.getLogger(__name__)

try:
    from appwrite.client import Client
    from appwrite.exception import AppwriteException
    from appwrite.permission import Permission
    from appwrite.query import Query
    from appwrite.role import Role
    from appwrite.services.account import Account
    from appwrite.services.tables_db import TablesDB

    _HAS_APPWRITE = True
except ImportError:  # pragma: no cover
    _HAS_APPWRITE = False
    Client = None  # type: ignore[assignment]
    Account = None  # type: ignore[assignment]
    TablesDB = None  # type: ignore[assignment]
    AppwriteException = Exception  # type: ignore[assignment]
    Permission = None  # type: ignore[assignment]
    Query = None  # type: ignore[assignment]
    Role = None  # type: ignore[assignment]


def _require_appwrite() -> None:
    if not _HAS_APPWRITE:
        raise RuntimeError(
            "The 'appwrite' package (>=21.0.0) is required for Appwrite auth. "
            "Install it:  pip install appwrite"
        )


def _to_dict(model: object) -> dict:
    """Convert an Appwrite Pydantic model to a plain dict for field access.

    In SDK v21+, Row objects store column data in a ``.data`` attribute
    that is NOT included in ``model_dump()``.  We merge it so callers can
    access ``doc["user_id"]`` transparently.
    """
    if hasattr(model, "model_dump"):
        d = model.model_dump()  # type: ignore[union-attr]
        # Row objects carry column values in a .data dict that model_dump() skips
        if isinstance(d, dict) and hasattr(model, "data") and isinstance(getattr(model, "data", None), dict):
            d.update(model.data)  # type: ignore[union-attr]
        return d
    return dict(model) if hasattr(model, "items") else {}  # type: ignore[return-value]


# ── Column schemas (documentation — actual tables created via Appwrite Console / API) ──

# linked_accounts:
#   user_id       text (required)
#   account_id    integer (required)
#   is_live       boolean
#   broker_name   text
#   account_number integer
#   label         text
#   linked_at     float
#
# user_config:
#   user_id              text (required, unique)
#   default_environment  text
#   preferred_currency   text
#   settings             longtext  # JSON blob
#
# account_state:
#   user_id                 text (required)
#   account_id              integer (required)
#   favourite_symbols       longtext  # JSON blob
#   chart_layout            text
#   notifications_enabled   boolean
#   extra                   longtext  # JSON blob


# ── AppwriteAuthBackend ───────────────────────────────────────────────────────


class AppwriteAuthBackend(AuthBackend):
    """Appwrite-Auth-backed authentication.

    Parameters
    ----------
    client:
        A configured :class:`appwrite.Client` instance.
    project_id:
        Appwrite project ID (used when creating per-request clients).
    endpoint:
        Appwrite API endpoint URL (captured at init — the SDK v21+ Client
        has no public getter for this value).
    """

    def __init__(self, client: Client, project_id: str = ""):  # type: ignore[valid-type]
        _require_appwrite()
        self._client = client
        self._project_id = project_id
        self._endpoint = client._endpoint  # type: ignore[attr-defined]
        self._account = Account(client)  # type: ignore[call-arg]

    async def register(self, email: str, password: str, name: str = "") -> UserIdentity:
        try:
            result = self._account.create(
                user_id="unique()",
                email=email,
                password=password,
                name=name or email.split("@")[0],
            )
            data = _to_dict(result)
            return UserIdentity(user_id=data["id"], email=email, name=name)
        except AppwriteException as exc:  # type: ignore[misc]
            raise AuthenticationFailed(str(exc)) from exc

    async def login(self, email: str, password: str) -> tuple[UserIdentity, str]:
        try:
            session = self._account.create_email_password_session(
                email=email, password=password
            )
            session_data = _to_dict(session)
            user_id = session_data["userid"]
            # Fetch user details via Users service (API key has users.read scope
            # but not account scope, so account.get() with API key fails).
            from appwrite.services.users import Users

            users_svc = Users(self._client)  # type: ignore[call-arg]
            user = users_svc.get(user_id=user_id)
            user_data = _to_dict(user)
            # Create a JWT for server-side token validation
            jwt_result = users_svc.create_jwt(user_id=user_id)
            jwt_data = _to_dict(jwt_result)
            token = jwt_data["jwt"]
        except AppwriteException as exc:  # type: ignore[misc]
            raise AuthenticationFailed(str(exc)) from exc

        identity = UserIdentity(
            user_id=user_id,
            email=user_data.get("email", email),
            name=user_data.get("name", ""),
        )
        logger.info("Appwrite user %s logged in", identity.user_id)
        return identity, token

    async def validate_token(self, token: str) -> UserIdentity | None:
        """Validate a JWT token and return the associated user identity.

        Uses Appwrite's built-in JWT validation (``set_jwt`` + ``account.get()``).
        JWTs are created server-side via ``users.create_jwt()`` during login.
        """
        try:
            client = Client()  # type: ignore[call-arg]
            client.set_endpoint(self._endpoint)
            client.set_project(self._project_id or self._client._config.get("project", ""))  # type: ignore[attr-defined]
            client.set_jwt(token)
            account = Account(client)  # type: ignore[call-arg]
            user = account.get()
            user_data = _to_dict(user)
        except Exception:
            return None
        return UserIdentity(
            user_id=user_data["id"],
            email=user_data.get("email", ""),
            name=user_data.get("name", ""),
        )

    async def logout(self, token: str) -> None:
        """Clear user sessions for the JWT holder.

        Attempts to decode the JWT to find the user, then deletes all their
        sessions via the Users service.  Falls back gracefully if the token
        is invalid or the user cannot be resolved.
        """
        try:
            identity = await self.validate_token(token)
            if identity is not None:
                from appwrite.services.users import Users

                users_svc = Users(self._client)  # type: ignore[call-arg]
                users_svc.delete_sessions(user_id=identity.user_id)
        except Exception as exc:
            logger.warning("Appwrite logout error: %s", exc)

    async def delete_user(self, user_id: str) -> None:
        raise AuthenticationFailed(
            "User deletion from Appwrite requires an admin API key. "
            "Delete the user via the Appwrite Console or server-side SDK."
        )

    def __repr__(self) -> str:
        return f"AppwriteAuthBackend(project={self._project_id})"


# ── AppwriteLinkStore ─────────────────────────────────────────────────────────


class AppwriteLinkStore(LinkStore):
    """TablesDB-backed cTrader account linking.

    Table **linked_accounts** columns:
        * user_id (string, required)
        * account_id (integer, required)
        * is_live (boolean)
        * broker_name (string)
        * account_number (integer)
        * label (string)
        * linked_at (float)

    Parameters
    ----------
    client:
        A configured :class:`appwrite.Client` instance (server-side, API key).
    database_id:
        TablesDB database identifier.
    table_id:
        Table identifier (default ``"linked_accounts"``).
    """

    def __init__(
        self,
        client: Client,  # type: ignore[valid-type]
        database_id: str,
        table_id: str = "linked_accounts",
    ):
        _require_appwrite()
        self._tables = TablesDB(client)  # type: ignore[call-arg]
        self._db = database_id
        self._table = table_id

    async def link_account(self, account: LinkedAccount) -> None:
        try:
            self._tables.create_row(
                database_id=self._db,
                table_id=self._table,
                row_id=f"{account.user_id}_{account.account_id}",
                data={
                    "user_id": account.user_id,
                    "account_id": account.account_id,
                    "is_live": account.is_live,
                    "broker_name": account.broker_name,
                    "account_number": account.account_number,
                    "label": account.label,
                    "linked_at": account.linked_at or time.time(),
                },
                permissions=[
                    Permission.read(Role.user(account.user_id)),
                    Permission.update(Role.user(account.user_id)),
                    Permission.delete(Role.user(account.user_id)),
                ],
            )
        except AppwriteException as exc:  # type: ignore[misc]
            raise BackendUnavailable(str(exc)) from exc

    async def unlink_account(self, user_id: str, account_id: int) -> bool:
        try:
            self._tables.delete_row(
                database_id=self._db,
                table_id=self._table,
                row_id=f"{user_id}_{account_id}",
            )
            return True
        except AppwriteException:  # type: ignore[misc]
            return False

    async def get_linked_accounts(self, user_id: str) -> list[LinkedAccount]:
        try:
            result = self._tables.list_rows(
                database_id=self._db,
                table_id=self._table,
                queries=[
                    Query.equal("user_id", user_id),  # type: ignore[misc]
                ],
            )
        except AppwriteException as exc:  # type: ignore[misc]
            raise BackendUnavailable(str(exc)) from exc

        accounts: list[LinkedAccount] = []
        for row in getattr(result, "rows", []):
            row_data = row.data if hasattr(row, "data") else {}
            accounts.append(
                LinkedAccount(
                    user_id=row_data.get("user_id", user_id),
                    account_id=row_data.get("account_id", 0),
                    is_live=row_data.get("is_live", False),
                    broker_name=row_data.get("broker_name", ""),
                    account_number=row_data.get("account_number", 0),
                    label=row_data.get("label", ""),
                    linked_at=row_data.get("linked_at", 0.0),
                )
            )
        return accounts

    async def get_owner(self, account_id: int) -> str | None:
        try:
            result = self._tables.list_rows(
                database_id=self._db,
                table_id=self._table,
                queries=[
                    Query.equal("account_id", account_id),  # type: ignore[misc]
                ],
            )
        except AppwriteException:  # type: ignore[misc]
            return None

        rows = getattr(result, "rows", [])
        if not rows:
            return None
        first = rows[0]
        row_data = first.data if hasattr(first, "data") else {}
        return row_data.get("user_id")

    def __repr__(self) -> str:
        return f"AppwriteLinkStore(db={self._db}, table={self._table})"


# ── AppwriteConfigStore ───────────────────────────────────────────────────────


class AppwriteConfigStore(ConfigStore):
    """TablesDB-backed user configuration.

    Table **user_config** columns:
        * user_id (string, required, unique)
        * default_environment (string)
        * preferred_currency (string)
        * settings (longtext — JSON blob)

    Parameters
    ----------
    client:
        A configured :class:`appwrite.Client` instance.
    database_id:
        TablesDB database identifier.
    table_id:
        Table identifier (default ``"user_config"``).
    """

    def __init__(
        self,
        client: Client,  # type: ignore[valid-type]
        database_id: str,
        table_id: str = "user_config",
    ):
        _require_appwrite()
        self._tables = TablesDB(client)  # type: ignore[call-arg]
        self._db = database_id
        self._table = table_id

    async def get_config(self, user_id: str) -> UserConfig:
        try:
            doc = self._tables.get_row(
                database_id=self._db,
                table_id=self._table,
                row_id=user_id,
            )
        except AppwriteException:  # type: ignore[misc]
            return UserConfig(user_id=user_id)

        doc_d = _to_dict(doc)
        return UserConfig(
            user_id=doc_d["user_id"],
            default_environment=doc_d.get("default_environment", "demo"),
            preferred_currency=doc_d.get("preferred_currency", "USD"),
            settings=json.loads(doc_d.get("settings", "{}")),
        )

    async def save_config(self, config: UserConfig) -> None:
        data = {
            "user_id": config.user_id,
            "default_environment": config.default_environment,
            "preferred_currency": config.preferred_currency,
            "settings": json.dumps(config.settings),
        }
        try:
            self._tables.create_row(
                database_id=self._db,
                table_id=self._table,
                row_id=config.user_id,
                data=data,
                permissions=[
                    Permission.read(Role.user(config.user_id)),
                    Permission.update(Role.user(config.user_id)),
                    Permission.delete(Role.user(config.user_id)),
                ],
            )
        except AppwriteException:  # type: ignore[misc]
            try:
                self._tables.update_row(
                    database_id=self._db,
                    table_id=self._table,
                    row_id=config.user_id,
                    data=data,
                )
            except AppwriteException as exc:  # type: ignore[misc]
                raise BackendUnavailable(str(exc)) from exc

    def __repr__(self) -> str:
        return f"AppwriteConfigStore(db={self._db}, table={self._table})"


# ── AppwriteStateStore ────────────────────────────────────────────────────────


class AppwriteStateStore(StateStore):
    """TablesDB-backed account-level preferences.

    Table **account_state** columns:
        * user_id (string, required)
        * account_id (integer, required)
        * favourite_symbols (longtext — JSON blob)
        * chart_layout (string)
        * notifications_enabled (boolean)
        * extra (longtext — JSON blob)

    The document ID is ``{user_id}_{account_id}``.

    Parameters
    ----------
    client:
        A configured :class:`appwrite.Client` instance.
    database_id:
        TablesDB database identifier.
    table_id:
        Table identifier (default ``"account_state"``).
    """

    def __init__(
        self,
        client: Client,  # type: ignore[valid-type]
        database_id: str,
        table_id: str = "account_state",
    ):
        _require_appwrite()
        self._tables = TablesDB(client)  # type: ignore[call-arg]
        self._db = database_id
        self._table = table_id

    def _doc_id(self, user_id: str, account_id: int) -> str:
        return f"{user_id}_{account_id}"

    async def get_preference(self, user_id: str, account_id: int) -> AccountPreference:
        try:
            doc = self._tables.get_row(
                database_id=self._db,
                table_id=self._table,
                row_id=self._doc_id(user_id, account_id),
            )
        except AppwriteException:  # type: ignore[misc]
            return AccountPreference(user_id=user_id, account_id=account_id)

        doc_d = _to_dict(doc)
        return AccountPreference(
            user_id=doc_d["user_id"],
            account_id=doc_d["account_id"],
            favourite_symbols=json.loads(doc_d.get("favourite_symbols", "[]")),
            chart_layout=doc_d.get("chart_layout", ""),
            notifications_enabled=doc_d.get("notifications_enabled", True),
            extra=json.loads(doc_d.get("extra", "{}")),
        )

    async def save_preference(self, pref: AccountPreference) -> None:
        data = {
            "user_id": pref.user_id,
            "account_id": pref.account_id,
            "favourite_symbols": json.dumps(pref.favourite_symbols),
            "chart_layout": pref.chart_layout,
            "notifications_enabled": pref.notifications_enabled,
            "extra": json.dumps(pref.extra),
        }
        doc_id = self._doc_id(pref.user_id, pref.account_id)
        perms = [
            Permission.read(Role.user(pref.user_id)),
            Permission.update(Role.user(pref.user_id)),
            Permission.delete(Role.user(pref.user_id)),
        ]
        try:
            self._tables.create_row(
                database_id=self._db,
                table_id=self._table,
                row_id=doc_id,
                data=data,
                permissions=perms,
            )
        except AppwriteException:  # type: ignore[misc]
            try:
                self._tables.update_row(
                    database_id=self._db,
                    table_id=self._table,
                    row_id=doc_id,
                    data=data,
                )
            except AppwriteException as exc:  # type: ignore[misc]
                raise BackendUnavailable(str(exc)) from exc

    def __repr__(self) -> str:
        return f"AppwriteStateStore(db={self._db}, table={self._table})"


# ── Column-type strings for table creation (reference) ────────────────────────


LINKED_ACCOUNTS_COLUMNS = {
    "user_id": "text",
    "account_id": "integer",
    "is_live": "boolean",
    "broker_name": "text",
    "account_number": "integer",
    "label": "text",
    "linked_at": "float",
}

USER_CONFIG_COLUMNS = {
    "user_id": "text",
    "default_environment": "text",
    "preferred_currency": "text",
    "settings": "longtext",
}

ACCOUNT_STATE_COLUMNS = {
    "user_id": "text",
    "account_id": "integer",
    "favourite_symbols": "longtext",
    "chart_layout": "text",
    "notifications_enabled": "boolean",
    "extra": "longtext",
}
