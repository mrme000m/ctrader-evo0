"""Unit tests for the auth layer (local backend, vault, middleware, hub).

Appwrite backends are tested in integration since they require a live instance.
"""

from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from ctrader_openapi.auth.backends.local_backend import (
    LocalAuthBackend,
    LocalConfigStore,
    LocalLinkStore,
    LocalStateStore,
)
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
    AuthError,
    TokenVaultError,
)
from ctrader_openapi.auth.middleware import _extract_token, _is_exempt
from ctrader_openapi.auth.registry import create_backends
from ctrader_openapi.auth.vault import LocalTokenVault

# ── Fixtures ──────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _isolate_env(monkeypatch):
    """Force local mode for all tests by default."""
    monkeypatch.setenv("CTRADER_AUTH_MODE", "local")


@pytest.fixture
def tmp_db(tmp_path):
    return tmp_path / "test_auth.db"


@pytest.fixture
def tmp_vault_db(tmp_path):
    return tmp_path / "test_vault.db"


@pytest.fixture
def auth_backend(tmp_db):
    return LocalAuthBackend(db_path=tmp_db, jwt_expiry_seconds=3600)


@pytest.fixture
def link_store(tmp_db):
    return LocalLinkStore(db_path=tmp_db)


@pytest.fixture
def config_store(tmp_db):
    return LocalConfigStore(db_path=tmp_db)


@pytest.fixture
def state_store(tmp_db):
    return LocalStateStore(db_path=tmp_db)


@pytest.fixture
def vault(tmp_vault_db):
    return LocalTokenVault(vault_path=tmp_vault_db, machine_secret="test-secret-for-pytest")


# ── Test: LocalAuthBackend ────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestLocalAuthBackend:
    async def test_register(self, auth_backend):
        identity = await auth_backend.register("test@example.com", "hunter2", "Test User")
        assert identity.user_id
        assert len(identity.user_id) == 32
        assert identity.email == "test@example.com"
        assert identity.name == "Test User"

    async def test_register_email_case_insensitive(self, auth_backend):
        await auth_backend.register("Test@Example.com", "pass1")
        with pytest.raises(AuthenticationFailed):
            await auth_backend.register("test@example.com", "pass2")

    async def test_login_and_validate(self, auth_backend):
        await auth_backend.register("login@example.com", "secret123")
        identity, token = await auth_backend.login("login@example.com", "secret123")
        assert identity.email == "login@example.com"
        assert token

        validated = await auth_backend.validate_token(token)
        assert validated is not None
        assert validated.user_id == identity.user_id
        assert validated.email == identity.email

    async def test_login_wrong_password(self, auth_backend):
        await auth_backend.register("login@example.com", "correct")
        with pytest.raises(AuthenticationFailed, match="Invalid email"):
            await auth_backend.login("login@example.com", "wrong")

    async def test_login_unknown_email(self, auth_backend):
        with pytest.raises(AuthenticationFailed, match="Invalid email"):
            await auth_backend.login("nobody@example.com", "pass")

    async def test_validate_bad_token(self, auth_backend):
        assert await auth_backend.validate_token("bogus.token.here") is None

    async def test_validate_none_token(self, auth_backend):
        assert await auth_backend.validate_token("") is None

    async def test_logout_is_noop(self, auth_backend):
        await auth_backend.register("logout@example.com", "pass")
        _, token = await auth_backend.login("logout@example.com", "pass")
        await auth_backend.logout(token)

    async def test_delete_user(self, auth_backend, link_store, tmp_db):
        identity = await auth_backend.register("del@example.com", "pass")
        await link_store.link_account(
            LinkedAccount(user_id=identity.user_id, account_id=1)
        )
        await auth_backend.delete_user(identity.user_id)
        assert await auth_backend.validate_token("any") is None

    async def test_login_email_whitespace_trim(self, auth_backend):
        await auth_backend.register("  spaced@example.com  ", "pass")
        identity, _ = await auth_backend.login("spaced@example.com", "pass")
        assert identity.email == "spaced@example.com"


# ── Test: LocalLinkStore ──────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestLocalLinkStore:
    async def test_link_and_get(self, link_store):
        acct = LinkedAccount(
            user_id="u1", account_id=100, is_live=True,
            broker_name="TestBroker", account_number=12345, label="Main",
        )
        await link_store.link_account(acct)

        links = await link_store.get_linked_accounts("u1")
        assert len(links) == 1
        assert links[0].account_id == 100
        assert links[0].is_live is True
        assert links[0].broker_name == "TestBroker"

    async def test_get_owner(self, link_store):
        await link_store.link_account(LinkedAccount(user_id="u1", account_id=100))
        owner = await link_store.get_owner(100)
        assert owner == "u1"

        assert await link_store.get_owner(999) is None

    async def test_unlink(self, link_store):
        await link_store.link_account(LinkedAccount(user_id="u1", account_id=100))
        assert await link_store.unlink_account("u1", 100) is True
        assert await link_store.unlink_account("u1", 100) is False
        assert await link_store.get_owner(100) is None

    async def test_multiple_users(self, link_store):
        await link_store.link_account(LinkedAccount(user_id="u1", account_id=1))
        await link_store.link_account(LinkedAccount(user_id="u2", account_id=2))
        assert len(await link_store.get_linked_accounts("u1")) == 1
        assert len(await link_store.get_linked_accounts("u2")) == 1
        assert len(await link_store.get_linked_accounts("u3")) == 0

    async def test_upsert_overwrites(self, link_store):
        await link_store.link_account(
            LinkedAccount(user_id="u1", account_id=1, label="first")
        )
        await link_store.link_account(
            LinkedAccount(user_id="u1", account_id=1, label="second")
        )
        links = await link_store.get_linked_accounts("u1")
        assert links[0].label == "second"


# ── Test: LocalConfigStore ────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestLocalConfigStore:
    async def test_defaults_when_absent(self, config_store):
        cfg = await config_store.get_config("u1")
        assert cfg.user_id == "u1"
        assert cfg.default_environment == "demo"
        assert cfg.preferred_currency == "USD"
        assert cfg.settings == {}

    async def test_save_and_load(self, config_store):
        cfg = UserConfig(
            user_id="u1",
            default_environment="live",
            preferred_currency="EUR",
            settings={"theme": "dark"},
        )
        await config_store.save_config(cfg)
        loaded = await config_store.get_config("u1")
        assert loaded.default_environment == "live"
        assert loaded.preferred_currency == "EUR"
        assert loaded.settings == {"theme": "dark"}

    async def test_upsert_updates(self, config_store):
        await config_store.save_config(UserConfig(user_id="u1", default_environment="demo"))
        await config_store.save_config(UserConfig(user_id="u1", default_environment="live"))
        assert (await config_store.get_config("u1")).default_environment == "live"


# ── Test: LocalStateStore ─────────────────────────────────────────────────────


@pytest.mark.asyncio
class TestLocalStateStore:
    async def test_defaults_when_absent(self, state_store):
        pref = await state_store.get_preference("u1", 1)
        assert pref.user_id == "u1"
        assert pref.account_id == 1
        assert pref.favourite_symbols == []
        assert pref.chart_layout == ""
        assert pref.notifications_enabled is True

    async def test_save_and_load(self, state_store):
        pref = AccountPreference(
            user_id="u1",
            account_id=1,
            favourite_symbols=[1, 2, 3],
            chart_layout="two-panel",
            notifications_enabled=False,
            extra={"pinned": True},
        )
        await state_store.save_preference(pref)
        loaded = await state_store.get_preference("u1", 1)
        assert loaded.favourite_symbols == [1, 2, 3]
        assert loaded.chart_layout == "two-panel"
        assert loaded.notifications_enabled is False
        assert loaded.extra == {"pinned": True}

    async def test_isolated_accounts(self, state_store):
        await state_store.save_preference(
            AccountPreference(user_id="u1", account_id=1, chart_layout="A")
        )
        await state_store.save_preference(
            AccountPreference(user_id="u1", account_id=2, chart_layout="B")
        )
        assert (await state_store.get_preference("u1", 1)).chart_layout == "A"
        assert (await state_store.get_preference("u1", 2)).chart_layout == "B"


# ── Test: LocalTokenVault ─────────────────────────────────────────────────────


class TestLocalTokenVault:
    def test_store_and_load(self, vault):
        vault.store_token("u1", 1, "access_a", "refresh_a", expires_at=time.time() + 3600)
        result = vault.load_token("u1", 1)
        assert result is not None
        assert result["access_token"] == "access_a"
        assert result["refresh_token"] == "refresh_a"

    def test_load_nonexistent(self, vault):
        assert vault.load_token("u1", 999) is None

    def test_overwrite(self, vault):
        vault.store_token("u1", 1, "old_access", "old_refresh")
        vault.store_token("u1", 1, "new_access", "new_refresh")
        result = vault.load_token("u1", 1)
        assert result["access_token"] == "new_access"

    def test_delete(self, vault):
        vault.store_token("u1", 1, "access", "refresh")
        assert vault.delete_token("u1", 1) is True
        assert vault.delete_token("u1", 1) is False
        assert vault.load_token("u1", 1) is None

    def test_list_tokens(self, vault):
        vault.store_token("u1", 1, "a1", "r1", expires_at=100)
        vault.store_token("u1", 2, "a2", "r2", expires_at=200)
        result = vault.list_tokens("u1")
        assert len(result) == 2
        ids = {r["account_id"] for r in result}
        assert ids == {1, 2}

    def test_list_tokens_empty_user(self, vault):
        assert vault.list_tokens("unknown") == []

    def test_list_all_tokens(self, vault):
        vault.store_token("u1", 1, "a1", "r1", expires_at=100)
        vault.store_token("u2", 2, "a2", "r2", expires_at=200)
        result = vault.list_all_tokens()
        assert len(result) == 2

    def test_count_tokens(self, vault):
        assert vault.count_tokens("u1") == 0
        vault.store_token("u1", 1, "a", "r")
        vault.store_token("u1", 2, "a", "r")
        assert vault.count_tokens("u1") == 2

    def test_user_isolation(self, vault):
        vault.store_token("u1", 1, "a1", "r1")
        vault.store_token("u2", 1, "a2", "r2")

        r1 = vault.load_token("u1", 1)
        r2 = vault.load_token("u2", 1)
        assert r1["access_token"] == "a1"
        assert r2["access_token"] == "a2"

    def test_wrong_key_yields_none(self, tmp_vault_db):
        vault_a = LocalTokenVault(vault_path=tmp_vault_db, machine_secret="secret_a")
        vault_a.store_token("u1", 1, "access", "refresh")

        vault_b = LocalTokenVault(vault_path=tmp_vault_db, machine_secret="secret_b")
        result = vault_b.load_token("u1", 1)
        assert result is None

    def test_with_metadata(self, vault):
        vault.store_token("u1", 1, "access", "refresh", meta={"broker": "Test"})
        result = vault.load_token("u1", 1)
        assert result["broker"] == "Test"

    def test_repr(self, vault):
        r = repr(vault)
        assert "LocalTokenVault" in r


# ── Test: Registry ────────────────────────────────────────────────────────────


class TestRegistry:
    def test_create_local_mode(self):
        auth, links, config, state, vault = create_backends(mode="local")
        assert isinstance(auth, AuthBackend)
        assert isinstance(links, LinkStore)
        assert isinstance(config, ConfigStore)
        assert isinstance(state, StateStore)
        assert isinstance(vault, LocalTokenVault)
        vault.close()

    def test_unknown_mode_raises(self):
        with pytest.raises(ValueError, match="Unknown CTRADER_AUTH_MODE"):
            create_backends(mode="bogus")


# ── Test: Middleware ──────────────────────────────────────────────────────────


class TestMiddlewareHelpers:
    def test_exempt_paths(self):
        for path in ["/", "/health", "/metrics", "/api/connect", "/callback",
                     "/api/auth/register", "/api/auth/login", "/static/main.js"]:
            assert _is_exempt(path), f"{path} should be exempt"

    def test_non_exempt_paths(self):
        for path in ["/api/status", "/api/trade", "/api/accounts", "/ws/events",
                     "/api/data", "/api/historical-bars"]:
            assert not _is_exempt(path), f"{path} should NOT be exempt"

    def test_extract_bearer_token(self):
        request = MagicMock()
        request.headers = {"Authorization": "Bearer abc123"}
        assert _extract_token(request) == "abc123"

    def test_extract_query_token(self):
        request = MagicMock()
        request.headers = {}
        request.query = {"token": "abc123"}
        assert _extract_token(request) == "abc123"

    def test_extract_no_token(self):
        request = MagicMock()
        request.headers = {}
        request.query = {}
        assert _extract_token(request) is None


# ── Test: Dataclass models ───────────────────────────────────────────────────


class TestAuthModels:
    def test_user_identity_defaults(self):
        uid = UserIdentity(user_id="abc")
        assert uid.email == ""
        assert uid.name == ""

    def test_linked_account_defaults(self):
        la = LinkedAccount(user_id="u1", account_id=1)
        assert la.is_live is False
        assert la.linked_at == 0.0

    def test_user_config_defaults(self):
        uc = UserConfig(user_id="u1")
        assert uc.default_environment == "demo"
        assert uc.preferred_currency == "USD"
        assert uc.settings == {}

    def test_account_preference_defaults(self):
        ap = AccountPreference(user_id="u1", account_id=1)
        assert ap.favourite_symbols == []
        assert ap.notifications_enabled is True


# ── Test: Exceptions ──────────────────────────────────────────────────────────


class TestExceptions:
    def test_exception_hierarchy(self):
        assert issubclass(AuthenticationFailed, AuthError)
        assert issubclass(TokenVaultError, AuthError)

    def test_exception_can_be_caught_as_base(self):
        try:
            raise AuthenticationFailed("bad password")
        except AuthError:
            pass
        else:
            pytest.fail("AuthenticationFailed should be caught as AuthError")
