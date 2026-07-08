# Auth Layer — Appwrite Research Findings

**Date:** 2026-07-08
**Purpose:** Ground-truth research for integrating Appwrite as the identity + database layer for `ctrader-openapi`.

---

## 1. Appwrite Python SDK

| Item | Finding |
|------|---------|
| Package | `appwrite` (PyPI) |
| Latest version | `21.0.0` |
| Python requirement | `>=3.9` |
| Compatible server | Appwrite Cloud (1.9.x) or self-hosted `>=1.6.x` |
| Install | `pip install appwrite` or `uv add appwrite` |

### Service imports

```python
from appwrite.client import Client
from appwrite.query import Query
from appwrite.services.tables_db import TablesDB     # NOT the old "Databases"
from appwrite.services.account import Account
from appwrite.services.users import Users
from appwrite.permission import Permission
from appwrite.role import Role
```

### Initialization

```python
client = Client()
client.set_endpoint("https://<REGION>.cloud.appwrite.io/v1")  # or self-hosted
client.set_project("<PROJECT_ID>")
client.set_key("<API_KEY>")        # server-side (admin)
# OR
client.set_jwt("<USER_JWT>")       # user-scoped (per-request)
```

---

## 2. Auth — JWT Pattern (Critical)

There is **no** `account.get_user(jwt)` or local JWT validation in the Python SDK. The Appwrite pattern is:

1. Client signs in with Appwrite → gets session
2. Server calls `users.create_jwt(user_id)` while authenticated with API key → gets JWT string
3. Client receives JWT and uses it in `Authorization: Bearer <jwt>` header
4. Backend creates a **fresh** `Client().set_jwt(jwt)` for that request
5. Backend makes an Appwrite API call (e.g., `account.get()`) with that client
6. If the call succeeds, the JWT is valid and the response contains user identity

**JWT lifetime:** 15 minutes (configurable via `duration` param).

### Code pattern for server-side validation

```python
from appwrite.client import Client
from appwrite.services.account import Account
from appwrite.services.users import Users

def login_and_get_jwt(client, email, password):
    account = Account(client)
    session = account.create_email_password_session(email=email, password=password)
    user_id = session.model_dump()["userid"]
    users = Users(client)
    jwt = users.create_jwt(user_id=user_id)
    return jwt.model_dump()["jwt"]

def validate_jwt(jwt: str, endpoint: str, project_id: str) -> str | None:
    client = Client()
    client.set_endpoint(endpoint)
    client.set_project(project_id)
    client.set_jwt(jwt)
    try:
        user = Account(client).get()  # succeeds → JWT valid, user is authenticated
        return user.model_dump()["id"]  # v21+ uses "id" not "$id"
    except Exception:
        return None
```

---

## 3. TablesDB — Schema Rules (Critical)

### No JSON / object column type

TablesDB is **strongly schema-based**. There is no `json`, `object`, or `map` column type. For structured nested data, options are:

| Approach | Use case |
|----------|----------|
| Flatten into scalar columns | Queryable fields |
| Separate related table with `relationship` column | Related entities |
| `longtext` column with serialized JSON | Opaque metadata (not queryable) |

### Supported column types

`string`, `varchar`, `integer`, `float`, `boolean`, `datetime`, `enum`, `email`, `ip`, `url`, `text`, `longtext`, `bigint`, `point`, `polygon`, `relationship`, `line`, `mediumtext`

Many support `array=True` for list-of-scalar columns.

### Row-level security

```python
# Table must be created with row_security=True
tables_db.create_table(
    row_security=True,
    permissions=[...],
)

# Each row gets user-scoped permissions
tables_db.create_row(
    permissions=[
        Permission.read(Role.user("<USER_ID>")),
        Permission.update(Role.user("<USER_ID>")),
        Permission.delete(Role.user("<USER_ID>")),
    ],
)
```

**Important:** `create` permission must be at **table level**. Row-level permissions only govern read/update/delete on existing rows.

---

## 4. Realtime — Python SDK Does NOT Support It (Critical)

Appwrite Realtime is a WebSocket-based push API. Official SDKs exist for: **Web (JS), Flutter, Android, Apple — but NOT Python.**

### What this means for the design

| Option | Viable? |
|--------|---------|
| Python SDK Realtime `subscribe()` | No — doesn't exist |
| Custom Python WebSocket client speaking Appwrite Realtime protocol | Yes, but undocumented protocol, fragile |
| Use existing SDK WebSocket gateway (`/ws/events`) for streaming | Yes — already built and working |
| Use Appwrite Realtime from a Web dashboard (JS SDK) | Yes — standard path |

**Decision:** Do NOT attempt server-side Appwrite Realtime subscriptions in Python. Use the SDK's existing WebSocket gateway for realtime event streaming. For a Web dashboard, use the JS SDK's Realtime to subscribe to TablesDB row changes.

---

## 5. Implications for the Auth Layer Design

### What changes from the original proposal

| Original idea | Adjusted |
|---------------|----------|
| Python subscribes to Appwrite Realtime for config changes | Drop. Use polling + existing WS gateway instead |
| `linked_accounts` as JSON array in a single row | Use a separate `linked_accounts` table with one row per link |
| `positions` / `orders` as nested JSON in `account_state` row | Use `longtext` for opaque snapshot, or separate `positions` table |
| JWT validated locally | Validate by making an Appwrite `account.get()` call with `set_jwt()` |

### What stays the same

- Appwrite Auth for user identity (sessions, JWT)
- Appwrite TablesDB for user config and linked accounts
- LocalTokenVault (encrypted SQLite) for cTrader tokens — no tokens in Appwrite
- Background token refresh in the SDK process
- `AuthenticatedHub` wraps `CTraderHub` with user identity scoping
