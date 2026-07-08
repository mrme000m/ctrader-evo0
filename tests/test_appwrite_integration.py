"""Integration tests for the Appwrite auth backend.

These tests require a live Appwrite instance with admin API key permissions.
All destructive operations run in the configured test database
(``CTRADER_APPWRITE_DATABASE_ID`` with ``_test`` suffix, default ``ctrader_auth_test``).

Prerequisites
-------------
Set these in ``.env``::

    APPWRITE_ENDPOINT=https://your.appwrite.io/v1
    APPWRITE_PROJECT_ID=...
    APPWRITE_API_KEY=standard_...
    CTRADER_APPWRITE_DATABASE_ID=ctrader_auth  (optional, defaults to ctrader_auth_test)

Usage::

    pytest tests/test_appwrite_integration.py -v
"""

from __future__ import annotations

import logging
import os
import time

import pytest

logger = logging.getLogger(__name__)

try:
    from appwrite.client import Client
    from appwrite.exception import AppwriteException
    from appwrite.query import Query
    from appwrite.services.tables_db import TablesDB
    from appwrite.services.users import Users

    _HAS_APPWRITE = True
except ImportError:
    _HAS_APPWRITE = False

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _HAS_APPWRITE, reason="appwrite SDK not installed"),
]


def _env(name: str, default: str = "") -> str:
    """Read env var, preferring CTRADER_APPWRITE_* over APPWRITE_* for compatibility."""
    from dotenv import load_dotenv

    load_dotenv()
    # CTRADER_APPWRITE_* takes precedence (used by registry)
    ctrader_key = f"CTRADER_APPWRITE_{name}"
    ctrader_val = os.environ.get(ctrader_key, "")
    if ctrader_val:
        return ctrader_val
    # Fall back to APPWRITE_* (used by older test configs)
    appwrite_key = f"APPWRITE_{name}"
    return os.environ.get(appwrite_key, default)


def _to_dict(model: object) -> dict:
    """Convert an Appwrite Pydantic model to a plain dict for field access.

    SDK v21+ Row objects carry column data in a ``.data`` attribute that
    ``model_dump()`` skips.  We merge it so callers can access column values
    directly (e.g. ``doc["user_id"]``).
    """
    if hasattr(model, "model_dump"):
        d = model.model_dump()  # type: ignore[union-attr]
        if isinstance(d, dict) and hasattr(model, "data") and isinstance(getattr(model, "data", None), dict):
            d.update(model.data)  # type: ignore[union-attr]
        return d
    return dict(model) if hasattr(model, "items") else {}  # type: ignore[return-value]


# ── Module-level fixtures ─────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def appwrite_client() -> Client:
    endpoint = _env("ENDPOINT")
    project_id = _env("PROJECT_ID")
    api_key = _env("API_KEY")
    if not all([endpoint, project_id, api_key]):
        pytest.skip(
            "APPWRITE_ENDPOINT/PROJECT_ID/API_KEY or "
            "CTRADER_APPWRITE_ENDPOINT/PROJECT_ID/API_KEY not set in .env"
        )
    c = Client()
    c.set_endpoint(endpoint)
    c.set_project(project_id)
    c.set_key(api_key)
    return c


@pytest.fixture(scope="module")
def tables(appwrite_client: Client) -> TablesDB:
    return TablesDB(appwrite_client)


@pytest.fixture(scope="module")
def users_service(appwrite_client: Client) -> Users:
    return Users(appwrite_client)


@pytest.fixture(scope="module")
def test_db_id() -> str:
    """Test database ID. Uses CTRADER_APPWRITE_DATABASE_ID + _test suffix."""
    base = _env("DATABASE_ID", "")
    return f"{base}_test" if base else "ctrader_auth_test"


# ── Phase 1: Audit existing resources ─────────────────────────────────────────


class TestAuditExistingResources:
    def test_list_databases(self, tables: TablesDB):
        dbs = tables.list()
        db_list = _to_dict(dbs).get("databases", [])
        assert len(db_list) >= 1
        db_names = {db.get("name", db.get("id", "?")) for db in db_list}
        logger.info("Databases: %s", db_names)

    def test_list_users(self, users_service: Users):
        ulist = users_service.list(queries=[Query.limit(3)])  # type: ignore[list-item]
        ul = _to_dict(ulist)
        total = ul.get("total", 0)
        logger.info("Total users: %d (showing %d)", total, len(ul.get("users", [])))


# ── Phase 2: Cleanup old resources ────────────────────────────────────────────


class TestCleanupOldResources:
    def test_delete_test_db_if_exists(self, tables: TablesDB, test_db_id: str):
        """Delete the test database to ensure a clean slate."""
        try:
            tables.delete(database_id=test_db_id)
            logger.info("Deleted test database: %s", test_db_id)
            # Brief pause to let Appwrite propagate the deletion
            time.sleep(1)
        except AppwriteException as exc:
            logger.info("%s does not exist or could not be deleted: %s", test_db_id, exc)

    def test_cleanup_old_test_users(self, users_service: Users):
        """Remove any leftover test users from prior runs."""
        try:
            ulist = users_service.list(queries=[Query.limit(100)])  # type: ignore[list-item]
            ul = _to_dict(ulist)
            users_list = ul.get("users", [])
            deleted = 0
            for user in users_list:
                email = user.get("email", "")
                uid = user.get("id", "")
                if "ittest_" in email or "ctrader.test" in email:
                    try:
                        users_service.delete(user_id=uid)
                        deleted += 1
                        logger.info("Deleted old test user: %s (%s)", email, uid)
                    except AppwriteException as exc:
                        logger.warning("Could not delete user %s: %s", email, exc)
            logger.info("Cleaned up %d old test users", deleted)
        except AppwriteException as exc:
            logger.warning("Could not list users for cleanup: %s", exc)


# ── Phase 3: Create ctrader auth database + schema ────────────────────────────


class TestCreateDatabase:
    def test_create_database(self, tables: TablesDB, test_db_id: str):
        db = tables.create(database_id=test_db_id, name="cTrader Auth Test")
        assert _to_dict(db)["id"] == test_db_id
        logger.info("Created database: %s", test_db_id)

    def test_create_linked_accounts_table(self, tables: TablesDB, test_db_id: str):
        from ctrader_openapi.auth.backends.appwrite_backend import LINKED_ACCOUNTS_COLUMNS

        tables.create_table(
            database_id=test_db_id,
            table_id="linked_accounts",
            name="Linked Accounts",
            row_security=True,
        )
        for col_name, col_type in LINKED_ACCOUNTS_COLUMNS.items():
            _create_column(
                tables,
                test_db_id,
                "linked_accounts",
                col_name,
                col_type,
                col_name in ("user_id", "account_id"),
            )
        logger.info("Created linked_accounts table with %d columns", len(LINKED_ACCOUNTS_COLUMNS))

    def test_create_user_config_table(self, tables: TablesDB, test_db_id: str):
        from ctrader_openapi.auth.backends.appwrite_backend import USER_CONFIG_COLUMNS

        tables.create_table(
            database_id=test_db_id,
            table_id="user_config",
            name="User Config",
            row_security=True,
        )
        for col_name, col_type in USER_CONFIG_COLUMNS.items():
            _create_column(
                tables,
                test_db_id,
                "user_config",
                col_name,
                col_type,
                col_name == "user_id",
            )
        logger.info("Created user_config table with %d columns", len(USER_CONFIG_COLUMNS))

    def test_create_account_state_table(self, tables: TablesDB, test_db_id: str):
        from ctrader_openapi.auth.backends.appwrite_backend import ACCOUNT_STATE_COLUMNS

        tables.create_table(
            database_id=test_db_id,
            table_id="account_state",
            name="Account State",
            row_security=True,
        )
        for col_name, col_type in ACCOUNT_STATE_COLUMNS.items():
            _create_column(
                tables,
                test_db_id,
                "account_state",
                col_name,
                col_type,
                col_name in ("user_id", "account_id"),
            )
        logger.info(
            "Created account_state table with %d columns", len(ACCOUNT_STATE_COLUMNS)
        )

    def test_verify_all_tables(self, tables: TablesDB, test_db_id: str):
        tbls = tables.list_tables(database_id=test_db_id)
        result = _to_dict(tbls)
        table_ids = {t.get("id", t.get("$id", "")) for t in result.get("tables", [])}
        expected = {"linked_accounts", "user_config", "account_state"}
        assert table_ids == expected, f"Expected {expected}, got {table_ids}"


# ── Phase 4: Backend integration (class-scoped: create one user per run) ──────


class TestAppwriteBackendIntegration:
    @pytest.fixture(scope="class")
    async def test_user(
        self, appwrite_client: Client, test_db_id: str, users_service: Users
    ):
        """Create one test user for all integration tests, auto-cleanup on teardown."""
        from ctrader_openapi.auth.backends.appwrite_backend import AppwriteAuthBackend

        project_id = _env("PROJECT_ID")
        auth = AppwriteAuthBackend(appwrite_client, project_id=project_id)

        timestamp = int(time.time() * 1000)
        email = f"ittest_{timestamp}@ctrader.test"

        identity = await auth.register(
            email=email, password="TestPass123!", name="Integration Test"
        )
        logger.info("Created test user: id=%s email=%s", identity.user_id, email)

        yield {
            "user_id": identity.user_id,
            "email": email,
            "auth": auth,
        }

        try:
            users_service.delete(user_id=identity.user_id)
            logger.info("Cleaned up test user: %s", identity.user_id)
        except AppwriteException as exc:
            logger.warning("Could not delete test user %s: %s", identity.user_id, exc)

    @pytest.fixture(scope="class")
    def backends(self, appwrite_client: Client, test_db_id: str):
        from ctrader_openapi.auth.backends.appwrite_backend import (
            AppwriteConfigStore,
            AppwriteLinkStore,
            AppwriteStateStore,
        )

        return {
            "links": AppwriteLinkStore(appwrite_client, database_id=test_db_id),
            "config": AppwriteConfigStore(appwrite_client, database_id=test_db_id),
            "state": AppwriteStateStore(appwrite_client, database_id=test_db_id),
        }

    # ── Auth tests ──────────────────────────────────────────────────────────

    async def test_register_and_login(self, test_user):
        auth = test_user["auth"]
        email = test_user["email"]
        uid = test_user["user_id"]

        identity, token = await auth.login(email, "TestPass123!")
        assert identity.user_id == uid
        assert identity.email == email
        assert token

        validated = await auth.validate_token(token)
        assert validated is not None
        assert validated.user_id == uid

    async def test_login_bad_password(self, test_user):
        from ctrader_openapi.auth.exceptions import AuthenticationFailed

        with pytest.raises(AuthenticationFailed):
            await test_user["auth"].login(test_user["email"], "WrongPass")

    async def test_validate_invalid_token(self, test_user):
        assert await test_user["auth"].validate_token("invalid.jwt.here") is None

    async def test_register_duplicate_fails(self, test_user):
        from ctrader_openapi.auth.exceptions import AuthenticationFailed

        with pytest.raises(AuthenticationFailed):
            await test_user["auth"].register(test_user["email"], "somepass")

    # ── Account linking tests ───────────────────────────────────────────────

    async def test_link_account(self, test_user, backends):
        from ctrader_openapi.auth.common import LinkedAccount

        uid = test_user["user_id"]
        acct = LinkedAccount(
            user_id=uid,
            account_id=46659639,
            is_live=False,
            broker_name="IC Markets",
            account_number=46659639,
            label="Demo Main",
        )
        await backends["links"].link_account(acct)
        linked = await backends["links"].get_linked_accounts(uid)
        assert len(linked) == 1
        assert linked[0].account_id == 46659639
        assert linked[0].broker_name == "IC Markets"

    async def test_get_owner(self, test_user, backends):
        owner = await backends["links"].get_owner(46659639)
        assert owner == test_user["user_id"]
        assert await backends["links"].get_owner(99999999) is None

    async def test_unlink_account(self, test_user, backends):
        import contextlib

        from ctrader_openapi.auth.common import LinkedAccount
        from ctrader_openapi.auth.exceptions import BackendUnavailable

        uid = test_user["user_id"]
        with contextlib.suppress(BackendUnavailable):
            await backends["links"].link_account(
                LinkedAccount(user_id=uid, account_id=46659639, label="temp")
            )
        assert await backends["links"].unlink_account(uid, 46659639) is True
        assert await backends["links"].unlink_account(uid, 46659639) is False
        assert await backends["links"].get_linked_accounts(uid) == []

    # ── Config tests ────────────────────────────────────────────────────────

    async def test_user_config_save_and_load(self, test_user, backends):
        from ctrader_openapi.auth.common import UserConfig

        uid = test_user["user_id"]
        cfg = UserConfig(
            user_id=uid,
            default_environment="live",
            preferred_currency="EUR",
            settings={"theme": "dark"},
        )
        await backends["config"].save_config(cfg)
        loaded = await backends["config"].get_config(uid)
        assert loaded.default_environment == "live"
        assert loaded.preferred_currency == "EUR"
        assert loaded.settings == {"theme": "dark"}

    async def test_user_config_update(self, test_user, backends):
        from ctrader_openapi.auth.common import UserConfig

        uid = test_user["user_id"]
        cfg = UserConfig(
            user_id=uid,
            default_environment="demo",
            preferred_currency="USD",
            settings={"theme": "light"},
        )
        await backends["config"].save_config(cfg)
        loaded = await backends["config"].get_config(uid)
        assert loaded.default_environment == "demo"
        assert loaded.preferred_currency == "USD"
        assert loaded.settings == {"theme": "light"}

    async def test_user_config_defaults_for_missing_user(self, backends):
        cfg = await backends["config"].get_config("nonexistent_user")
        assert cfg.user_id == "nonexistent_user"
        assert cfg.default_environment == "demo"
        assert cfg.preferred_currency == "USD"

    # ── Account preference tests ────────────────────────────────────────────

    async def test_account_preference_save_and_load(self, test_user, backends):
        from ctrader_openapi.auth.common import AccountPreference

        uid = test_user["user_id"]
        pref = AccountPreference(
            user_id=uid,
            account_id=1,
            favourite_symbols=[1, 2, 3],
            chart_layout="three-panel",
            notifications_enabled=False,
            extra={"pinned": True},
        )
        await backends["state"].save_preference(pref)
        loaded = await backends["state"].get_preference(uid, 1)
        assert loaded.favourite_symbols == [1, 2, 3]
        assert loaded.chart_layout == "three-panel"
        assert loaded.notifications_enabled is False
        assert loaded.extra == {"pinned": True}

    async def test_account_preference_update(self, test_user, backends):
        from ctrader_openapi.auth.common import AccountPreference

        uid = test_user["user_id"]
        pref = AccountPreference(
            user_id=uid,
            account_id=1,
            favourite_symbols=[4, 5],
            chart_layout="single-panel",
            notifications_enabled=True,
            extra={},
        )
        await backends["state"].save_preference(pref)
        loaded = await backends["state"].get_preference(uid, 1)
        assert loaded.favourite_symbols == [4, 5]
        assert loaded.chart_layout == "single-panel"
        assert loaded.notifications_enabled is True

    async def test_account_preference_user_isolation(self, test_user, backends):
        uid = test_user["user_id"]
        # Account 2 should have defaults (not mixed with account 1)
        pref = await backends["state"].get_preference(uid, 2)
        assert pref.user_id == uid
        assert pref.account_id == 2
        assert pref.favourite_symbols == []

        # Account 1 still has its own data
        loaded = await backends["state"].get_preference(uid, 1)
        assert loaded.favourite_symbols == [4, 5]

    async def test_account_preference_defaults_for_missing(self, backends):
        pref = await backends["state"].get_preference("nonexistent_user", 999)
        assert pref.user_id == "nonexistent_user"
        assert pref.account_id == 999
        assert pref.notifications_enabled is True


# ── Helpers ───────────────────────────────────────────────────────────────────


def _create_column(
    tables: TablesDB,
    database_id: str,
    table_id: str,
    column_name: str,
    column_type: str,
    required: bool = False,
) -> None:
    method_map: dict[str, object] = {
        "text": tables.create_text_column,
        "integer": tables.create_integer_column,
        "float": tables.create_float_column,
        "boolean": tables.create_boolean_column,
        "longtext": tables.create_longtext_column,
    }
    method = method_map[column_type]
    method(
        database_id=database_id,
        table_id=table_id,
        key=column_name,
        required=required,
    )  # type: ignore[call-arg]
