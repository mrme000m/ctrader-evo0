# Demo vs Live Account: API Differences

**Source:** https://help.ctrader.com/open-api/ (official cTrader Open API docs, verified 2026-07-07)

## Core Finding: No API-Level Differences

The official docs state:

> *"You can use cTrader Open API to trade on behalf of both demo and live accounts."*
>
> *"There are no hard restrictions, and you may freely choose to start development and testing under a live account."*

Every ProtoOA message — auth, market data, orders, positions, deals, history, account info — works identically on both account types. **No API features are exclusive to either demo or live.** The same protocol, the same messages, the same rate limits.

## What Is Different

| Aspect | Demo | Live |
|--------|------|------|
| **Endpoint host** | `demo.ctraderapi.com:5035` (TCP) / `:5036` (WS) | `live.ctraderapi.com:5035` (TCP) / `:5036` (WS) |
| **Broker Open API permission** | Usually enabled by default | Broker may disable; must be verified per account |
| **Symbol availability** | Subset of instruments (broker-dependent) | All instruments the broker offers |
| **Market conditions** | Simulated spreads/execution | Real spreads, slippage, commission |
| **Account lifecycle** | Balance resets periodically | Persistent real-money account |
| **Margin calls / stop-out** | Simulated or disabled | Real execution |
| **Historical data depth** | May be limited depth | Full depth |

Rate limits are **identical** on both:
- 50 non-historical requests/sec/connection
- 5 historical requests/sec/connection

## Implications for Integration Tests

### All Tests CAN Run on Demo

Since the ProtoOA message surface is identical, every test written for demo will work on live after changing the endpoint. No test needs to be skipped on demo based on API capability.

### Recommended Test Strategy

| Test Category | Run on Demo? | Run on Live? | Notes |
|--------------|-------------|-------------|-------|
| Auth & connection | Yes | Optional | Same flow, different host |
| Symbol/market data | Yes | Optional | Demo may have fewer symbols |
| Subscribe ticks | Yes | Optional | Same subscription protocol |
| Order placement | Yes | Optional | Demo has no real execution risk |
| Position lifecycle | Yes | Optional | Same state machine |
| Deal/order history | Yes | Optional | Demo history may be empty |
| Margin calculations | Yes | Recommended | Demo margin rules may differ from broker |
| Error handling | Yes | Optional | Same error codes |
| Rate limit behavior | Yes | Optional | Same limits on both |
| Broker-specific validation | No | Required | e.g., KYC checks, compliance rules |

### What Needs Live (and Why)

| Scenario | Reason |
|----------|--------|
| Testing broker-level Open API permissions | Some brokers restrict Open API on live accounts; demo is always open |
| Real-market slippage/execution quality | Demo uses simulated fills |
| Commission/fee calculations | Demo may not charge fees |
| Margin close-out at broker rules | Demo stop-out may differ from broker policy |
| Full symbol list access | Demo may expose fewer pairs/assets |
| Production deployment validation | Verify broker permits the integration |

### Current Test Layout

The repository already follows the correct pattern:

```
tests/
├── conftest.py                  # Fixtures default to use_live=False
├── test_integration_core.py     # Connection, auth, market data (demo only)
├── test_integration_trading.py  # Margin, PnL, orders, deals (demo only)
├── test_integration_rest.py     # REST server endpoints (demo only)
├── test_messages.py             # Unit: message registry (no connection needed)
├── test_models.py               # Unit: domain models (no connection needed)
└── test_enums.py                # Unit: enum wrappers (no connection needed)
```

All integration tests use `is_live=False` / `use_live=False`. If a live test suite is added later, it should:

1. Use `use_live=True` / `is_live=True` in fixtures
2. Require `LIVE_ACCOUNT_ID` and `LIVE_ACCESS_TOKEN` in `.env` or a separate `tokens-live.json`
3. Be gated behind a separate pytest marker (e.g., `@pytest.mark.live`)
4. Never run in CI — only on demand

## Summary

The cTrader Open API does **not** distinguish between demo and live accounts at the protocol level. All ProtoOA messages are available on both. The differences are entirely environmental (endpoint, broker settings, symbol availability, real vs simulated execution). Integration tests should run against demo by default, with live reserved for broker-specific validation and pre-production verification.
