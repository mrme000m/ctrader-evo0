"""Convenience layer for intuitive single-account trading.

This module is part of the ``[trading]`` optional feature layer. It provides
a :class:`TradingAccount` wrapper that sits on top of the core
:class:`~ctrader_openapi.CTraderHub` and exposes human-friendly order
methods with automatic symbol-name resolution.

Example::

    from ctrader_openapi import CTraderHub
    from ctrader_openapi.convenience import TradingAccount

    hub = CTraderHub(client_id="...", client_secret="...")
    await hub.add_account(123, "token...")
    await hub.connect_all()

    acct = TradingAccount(hub, 123)
    await acct.market_buy("EURUSD", 0.1, sl=1.0500, tp=1.0600)
    await acct.limit_sell("EURUSD", 0.1, price=1.0600, trailing_sl_pips=20)
    await acct.oco_bracket("EURUSD", entry=1.0500, stop=1.0450, limit=1.0600, lots=0.1)
"""

from __future__ import annotations

from ctrader_openapi.convenience.account import TradingAccount

__all__ = ["TradingAccount"]
