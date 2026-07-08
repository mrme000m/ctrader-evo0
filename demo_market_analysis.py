#!/usr/bin/env python3
"""
Demo: Start data collection and get market analysis from cTrader Open API.

This script:
  1. Loads the demo account token from tokens.json
  2. Connects to cTrader demo servers
  3. Loads available symbols and finds EURUSD (or a fallback)
  4. Subscribes to live spot ticks AND depth (order book) events
  5. Collects data for ~30 seconds
  6. Runs market analysis via the market-data layer:
     • Order book / depth indicators (spread, imbalance, bid/ask volumes)
     • Tick data stats (count, min/max/mean prices, VWAP, ticks/sec)
     • Momentum indicators (RSI, Momentum, Stochastic, MACD)
     • Trend indicators (SMA, EMA, ATR)
  7. Prints a formatted report

Usage:
    export CTRADER_CLIENT_ID=your_client_id
    export CTRADER_CLIENT_SECRET=your_client_secret
    python demo_market_analysis.py

Requirements:
    pip install -e ".[dev]"
    numpy is required for indicators (pip install numpy)
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ctrader_openapi import CTraderHub
from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick, StreamEvent
from ctrader_openapi.common.enums import TrendbarPeriod
from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.store import MarketDataStore


# ── Configuration ────────────────────────────────────────────────────────────

TOKENS_PATH = Path("/Volumes/ExMac/code/ssfx/frm-evo/ctrader-evo0/tokens.json")
TRADE_SYMBOL = "EURUSD"
COLLECT_SECONDS = 30
FIRST_EVENT_TIMEOUT = 10  # seconds to wait for the first tick before warning


def load_demo_token(path: Path = TOKENS_PATH) -> tuple[int, str, bool]:
    """Return (account_id, access_token, is_live) from tokens.json."""
    data = json.loads(path.read_text())
    accounts = data.get("accounts", {})
    if not accounts:
        raise RuntimeError("No accounts in tokens.json")
    # Pick the first demo account
    for account_id_str, meta in accounts.items():
        account_id = int(account_id_str)
        is_live = bool(meta.get("is_live", meta.get("live", False)))
        token = meta["access_token"]
        if not is_live:
            return account_id, token, is_live
    # Fallback to first account regardless
    first_id, first_meta = next(iter(accounts.items()))
    return int(first_id), first_meta["access_token"], bool(first_meta.get("is_live", False))


async def _wait_for_first_tick(
    md,
    symbol_id: int,
    timeout: float = FIRST_EVENT_TIMEOUT,
) -> SpotTick | None:
    """Poll the live-tick cache until the first tick arrives (or timeout)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        tick = md.get_last_tick(symbol_id)
        if tick is not None:
            return tick
        await asyncio.sleep(0.2)
    return None


async def collect_live_data(
    hub: CTraderHub,
    account_id: int,
    symbol_id: int,
    symbol_name: str,
    duration_sec: int = COLLECT_SECONDS,
) -> MarketDataStore:
    """Subscribe to ticks + depth, collect into MarketDataStore for N seconds."""

    print(f"\n{'=' * 60}")
    print(f"  Collecting live data for {symbol_name} (id={symbol_id})")
    print(f"  Duration: {duration_sec}s")
    print(f"{'=' * 60}\n")

    store = MarketDataStore(f"demo_market_data_{int(time.time())}.db")
    conn = hub.get_connection(is_live=False)
    md = conn.market_data

    # ── Subscribe ────────────────────────────────────────────────────────────
    print("  Subscribing to spot ticks...")
    await md.subscribe_spots(account_id, [symbol_id])
    print("  Subscribing to depth quotes...")
    try:
        await md.subscribe_depth(account_id, [symbol_id])
        depth_enabled = True
    except Exception as exc:
        print(f"    ⚠️  Depth subscription failed: {exc}")
        depth_enabled = False

    # ── Event handler ────────────────────────────────────────────────────────
    # IMPORTANT: The connection publishes StreamEvent objects (not raw SpotTick).
    # We inspect event.event_type and event.payload to extract data.
    book = OrderBookBuilder(symbol_id=symbol_id, max_levels=20)
    tick_count = 0
    depth_count = 0
    first_tick_seen = False

    async def on_event(event: Any) -> None:
        nonlocal tick_count, depth_count, first_tick_seen

        # Handle both StreamEvent (from connection) and raw models
        if isinstance(event, StreamEvent):
            etype = event.event_type
            payload = event.payload
        elif isinstance(event, SpotTick):
            etype = "SPOT"
            payload = event
        elif isinstance(event, DepthQuote):
            etype = "DEPTH"
            payload = event
        elif isinstance(event, dict) and event.get("type") == "DEPTH_DELETE":
            etype = "DEPTH"
            payload = event
        else:
            return

        if etype == "SPOT" and isinstance(payload, dict):
            tick_count += 1
            first_tick_seen = True
            tick = SpotTick(
                symbol_id=payload.get("symbolId", symbol_id),
                symbol_name=payload.get("symbolName", symbol_name),
                bid=payload.get("bid", 0.0),
                ask=payload.get("ask", 0.0),
                timestamp_ms=payload.get("timestamp", int(time.time() * 1000)),
                account_id=payload.get("account_id", account_id),
            )
            try:
                await store.store_tick(tick)
            except Exception:
                pass
            if tick_count % 20 == 0:
                print(f"\n  [tick]  bid={tick.bid:.5f}  ask={tick.ask:.5f}")
        elif etype in ("DEPTH", "DEPTH_DELETE"):
            depth_count += 1
            # Normalise camelCase keys from StreamEvent payload to snake_case
            # expected by OrderBookBuilder.apply_event
            normalised: dict[str, Any] = {}
            if isinstance(payload, dict):
                normalised = {k: v for k, v in payload.items()}
                if "quoteId" in normalised:
                    normalised["quote_id"] = normalised.pop("quoteId")
                if "symbolId" in normalised:
                    normalised["symbol_id"] = normalised.pop("symbolId")
            elif isinstance(payload, DepthQuote):
                normalised = {
                    "quote_id": payload.quote_id,
                    "symbol_id": payload.symbol_id,
                    "type": payload.type,
                    "price": payload.price,
                    "size": payload.size,
                }
            book.apply_event(normalised)
            # Persist to store (skip deletes)
            if normalised.get("type") != "DEPTH_DELETE" and isinstance(payload, dict):
                try:
                    q = DepthQuote(
                        quote_id=normalised.get("quote_id", 0),
                        symbol_id=normalised.get("symbol_id", symbol_id),
                        type=normalised.get("type", "BID"),
                        price=normalised.get("price", 0.0),
                        size=normalised.get("size", 0.0),
                        account_id=account_id,
                        timestamp_ms=int(time.time() * 1000),
                    )
                    await store.store_depth_quote(q)
                except Exception:
                    pass

    hub.on_event(on_event)

    # ── Wait for first tick (diagnostic) ─────────────────────────────────────
    print(f"  Waiting up to {FIRST_EVENT_TIMEOUT}s for the first tick...")
    first_tick = await _wait_for_first_tick(md, symbol_id, timeout=FIRST_EVENT_TIMEOUT)
    if first_tick:
        print(f"  ✅ First tick received via cache: bid={first_tick.bid:.5f} ask={first_tick.ask:.5f}")
    else:
        print(f"  ⚠️  No tick in live cache after {FIRST_EVENT_TIMEOUT}s — events may still arrive.")
        # Fallback: did our event handler see anything?
        await asyncio.sleep(1)
        if not first_tick_seen:
            print("  ⚠️  Event handler also has not seen any ticks.")
            print("      Possible causes:")
            print("        • Symbol ID mismatch (subscribed vs resolved)")
            print("        • Account not fully authorized on server")
            print("        • Network latency or rate limiting")
            print("        • cTrader server not streaming for this symbol")

    # ── Collection loop ──────────────────────────────────────────────────────
    start = time.time()
    while time.time() - start < duration_sec:
        elapsed = time.time() - start
        remaining = duration_sec - elapsed
        status = "🟢 receiving" if first_tick_seen else "⏳ waiting"
        print(
            f"\r  [{status}] Elapsed: {elapsed:.1f}s | "
            f"Ticks: {tick_count} | Depth events: {depth_count}     ",
            end="",
            flush=True,
        )
        await asyncio.sleep(0.5)

    print(
        f"\n\n  ✅ Collection complete: {tick_count} ticks, "
        f"{depth_count} depth events\n"
    )

    # ── Persist book snapshot ────────────────────────────────────────────────
    if depth_count > 0:
        snapshot = book.snapshot(int(time.time() * 1000), account_id)
        await store.store_book_snapshot(
            symbol_id=snapshot.symbol_id,
            bids=snapshot.bids,
            asks=snapshot.asks,
            timestamp_ms=snapshot.timestamp_ms,
            account_id=snapshot.account_id,
        )

    # ── Fetch historical bars for indicator seeding ──────────────────────────
    print("  Fetching historical bars (M1) for indicator computation...")
    try:
        now_ms = int(time.time() * 1000)
        from_ts = now_ms - 24 * 60 * 60 * 1000
        bars = await hub.get_historical_bars(
            account_id=account_id,
            symbol_id=symbol_id,
            period="M1",
            from_timestamp=from_ts,
            to_timestamp=now_ms,
            count=200,
            is_live=False,
        )
        print(f"  Received {len(bars)} historical bars")
        bar_objs = []
        for b in bars:
            bar_objs.append(
                Bar(
                    symbol_id=b.symbol_id,
                    account_id=account_id,
                    period="M1",
                    timestamp_ms=b.timestamp_ms,
                    open=b.open,
                    high=b.high,
                    low=b.low,
                    close=b.close,
                    volume=b.volume,
                    symbol_name=b.symbol_name,
                )
            )
        if bar_objs:
            await store.store_bars(bar_objs)
            await store.flush()
            print(f"  Stored and flushed {len(bar_objs)} bars")
    except Exception as exc:
        print(f"  ⚠️  Could not fetch historical bars: {exc}")

    # Flush any remaining live data before returning
    await store.flush()
    return store


async def analyze_market(
    store: MarketDataStore,
    symbol_id: int,
    symbol_name: str,
) -> None:
    """Run order-book, tick, and momentum analysis and print report."""

    query = DataQueryService(
        store=store,
        live_ticks={},
        live_books={},
        bus=None,
    )
    indicators = IndicatorService(store)

    print(f"\n{'=' * 60}")
    print(f"  📊 MARKET ANALYSIS REPORT — {symbol_name}")
    print(f"  {datetime.now(timezone.utc).isoformat()}")
    print(f"{'=' * 60}\n")

    # ── 1. Order Book / Depth Analysis ─────────────────────────────────────
    print("  📚 ORDER BOOK ANALYSIS")
    print("  " + "-" * 40)
    book = await query.current_book(symbol_id)
    if book:
        print(f"    Best Bid:       {book.bids[0][0]:.5f} ({book.bids[0][1]:.2f})")
        print(f"    Best Ask:       {book.asks[0][0]:.5f} ({book.asks[0][1]:.2f})")
        print(f"    Spread:         {book.spread:.5f} ({(book.spread * 10000):.1f} pips)")
        print(f"    Mid Price:      {book.mid:.5f}")
        print(f"    Bid Volume:     {book.total_bid_volume:.2f}")
        print(f"    Ask Volume:     {book.total_ask_volume:.2f}")
        print(f"    Imbalance:      {book.imbalance:+.4f} (positive = more bids)")
        print(f"    Depth Levels:   {book.depth_levels}")
        print(f"\n    Top 5 Bids:")
        for price, size in book.bids[:5]:
            print(f"      {price:.5f}  →  {size:>10.2f}")
        print(f"    Top 5 Asks:")
        for price, size in book.asks[:5]:
            print(f"      {price:.5f}  →  {size:>10.2f}")
    else:
        print("    No order book data available.")

    # ── 2. Tick Data Statistics ────────────────────────────────────────────
    print(f"\n  📈 TICK DATA STATISTICS")
    print("  " + "-" * 40)
    now_ms = int(time.time() * 1000)
    from_ms = now_ms - 60_000  # last minute

    latest_tick = await store.get_latest_tick(symbol_id)
    if latest_tick:
        print(f"    Latest Bid:     {latest_tick.bid:.5f}")
        print(f"    Latest Ask:     {latest_tick.ask:.5f}")
        ts = datetime.fromtimestamp(latest_tick.timestamp_ms / 1000, tz=timezone.utc).isoformat()
        print(f"    Timestamp:      {ts}")

    stats = await query.tick_statistics(symbol_id, from_ms, now_ms)
    if stats:
        print(f"    Ticks (1min):   {stats.tick_count}")
        print(f"    Ticks/sec:      {stats.ticks_per_second:.1f}")
        print(f"    Bid min/max:    {stats.bid_min:.5f} / {stats.bid_max:.5f}")
        print(f"    Ask min/max:    {stats.ask_min:.5f} / {stats.ask_max:.5f}")
        print(f"    Spread mean:    {stats.spread_mean:.5f}")
        print(f"    VWAP:           {stats.vwap:.5f}")
    else:
        print("    Not enough tick data for statistics.")

    # ── 3. Momentum Indicators ─────────────────────────────────────────────
    print(f"\n  🚀 MOMENTUM INDICATORS")
    print("  " + "-" * 40)

    momentum_calcs = [
        ("RSI", {"period": 14}),
        ("Momentum", {"period": 14}),
        ("Stochastic", {"period": 14}),
        ("MACD", {"fast": 12, "slow": 26, "signal": 9}),
    ]

    for name, params in momentum_calcs:
        try:
            latest = await indicators.compute_latest(symbol_id, "M1", name, params)
            if latest:
                if latest.values:
                    print(f"    {name:15s}  {latest.values}")
                else:
                    print(f"    {name:15s}  {latest.value:.4f}")
            else:
                print(f"    {name:15s}  (insufficient data)")
        except Exception as exc:
            print(f"    {name:15s}  error: {exc}")

    # ── 4. Trend / Volatility Indicators ───────────────────────────────────
    print(f"\n  📉 TREND & VOLATILITY INDICATORS")
    print("  " + "-" * 40)

    trend_calcs = [
        ("SMA", {"period": 20}),
        ("EMA", {"period": 20}),
        ("SMA", {"period": 50}),
        ("ATR", {"period": 14}),
    ]

    for name, params in trend_calcs:
        try:
            latest = await indicators.compute_latest(symbol_id, "M1", name, params)
            if latest:
                period = params.get("period", "")
                label = f"{name}{period}"
                print(f"    {label:15s}  {latest.value:.5f}")
            else:
                print(f"    {name:15s}  (insufficient data)")
        except Exception as exc:
            print(f"    {name:15s}  error: {exc}")

    # ── 5. Full Analysis Report ────────────────────────────────────────────
    print(f"\n  📋 FULL ANALYSIS REPORT")
    print("  " + "-" * 40)

    bars = await query.bar_history(symbol_id, "M1", 0, now_ms, limit=1000)
    print(f"    Bars in store:  {len(bars)}")
    if len(bars) >= 10:
        closes = [b.close for b in bars]
        highs = [b.high for b in bars]
        lows = [b.low for b in bars]
        volumes = [b.volume for b in bars]
        current = closes[-1]
        p_open = closes[0]
        change = current - p_open
        change_pct = (change / p_open) * 100 if p_open else 0.0
        period_high = max(highs)
        period_low = min(lows)
        range_pips = period_high - period_low

        print(f"    Period:         Last {len(bars)} M1 candles")
        print(f"    Current Price:  {current:.5f}")
        print(f"    Open Price:     {p_open:.5f}")
        print(f"    Change:         {change:+.5f} ({change_pct:+.3f}%)")
        print(f"    Period High:    {period_high:.5f}")
        print(f"    Period Low:     {period_low:.5f}")
        print(f"    Range:          {range_pips:.5f} ({range_pips * 10000:.1f} pips)")
        print(f"    Total Volume:   {sum(volumes):.0f}")
        print(f"    Avg Volume:     {sum(volumes) / len(volumes):.0f}")
    else:
        print(f"    Only {len(bars)} bars available — need more for analysis.")

    vwap = await query.vwap(symbol_id, from_ms, now_ms)
    if vwap:
        print(f"    VWAP:           {vwap:.5f}")

    print(f"\n{'=' * 60}")
    print("  Analysis complete.")
    print(f"{'=' * 60}\n")


async def main() -> None:
    # ── Load credentials ─────────────────────────────────────────────────────
    client_id = os.environ.get("CTRADER_CLIENT_ID", "")
    client_secret = os.environ.get("CTRADER_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        print("ERROR: Set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET env vars.")
        raise SystemExit(1)

    account_id, token, is_live = load_demo_token()
    print(f"Token loaded — Account {account_id} ({'LIVE' if is_live else 'DEMO'})")

    # ── Create hub and connect ───────────────────────────────────────────────
    hub = CTraderHub(client_id=client_id, client_secret=client_secret)
    await hub.add_account(account_id, token, is_live=is_live)
    await hub.connect_all()
    print(f"Connected to cTrader {'live' if is_live else 'demo'} server.")

    # ── Load symbols and find EURUSD ─────────────────────────────────────────
    conn = hub.get_connection(is_live)
    symbol_ids = await conn.market_data.load_symbols(account_id, enrich_limit=200)
    print(f"Loaded {len(symbol_ids)} symbols.")

    symbol_id = conn.market_data.resolve_symbol(TRADE_SYMBOL)
    if symbol_id is None:
        for sid in symbol_ids:
            name = conn.market_data.get_symbol(sid)
            if name and len(name.name) == 6:
                symbol_id = sid
                break
        if symbol_id is None and symbol_ids:
            symbol_id = symbol_ids[0]
    symbol_name = conn.market_data.get_symbol(symbol_id)
    symbol_name_str = symbol_name.name if symbol_name else str(symbol_id)
    print(f"Selected symbol: {symbol_name_str} (id={symbol_id})")

    # ── Collect live data ────────────────────────────────────────────────────
    store = await collect_live_data(hub, account_id, symbol_id, symbol_name_str)

    # ── Run analysis ─────────────────────────────────────────────────────────
    await analyze_market(store, symbol_id, symbol_name_str)

    # ── Cleanup ──────────────────────────────────────────────────────────────
    await hub.disconnect_all()
    print("Disconnected. Done!\n")


if __name__ == "__main__":
    asyncio.run(main())
