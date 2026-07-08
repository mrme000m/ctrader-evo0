#!/usr/bin/env python3
"""
XAUUSD Market Context — Simplified real-time directional analysis.

Collects live ticks + depth for ~10 s, fetches M1/M5/H1 bars, and prints
a single-page context report focused on immediate direction + magnitude.

Target: symbol_id 412 (XAUUSD) on the demo account from tokens.json.

Usage:
    export CTRADER_CLIENT_ID=...
    export CTRADER_CLIENT_SECRET=...
    python demo_xau_context.py

The report answers three trader questions:
  1. Where is price now vs recent M1/M5/H1 structure?
  2. Is the order book leaning bullish or bearish?
  3. How far could the next move reasonably go (ATR-based magnitude)?
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ctrader_openapi import CTraderHub
from ctrader_openapi.common.models import Bar, DepthQuote, SpotTick, StreamEvent
from ctrader_openapi.market_data.book_builder import OrderBookBuilder
from ctrader_openapi.market_data.indicators import IndicatorService
from ctrader_openapi.market_data.query import DataQueryService
from ctrader_openapi.market_data.store import MarketDataStore

# ── Config ───────────────────────────────────────────────────────────────────
TOKENS_PATH = Path("/Volumes/ExMac/code/ssfx/frm-evo/ctrader-evo0/tokens.json")
SYMBOL_ID = int(os.environ.get("SYMBOL_ID", "41"))     # 41 = XAUUSD on Pepperstone demo
SYMBOL_NAME = os.environ.get("SYMBOL_NAME", "XAUUSD")
LIVE_WAIT_S = int(os.environ.get("LIVE_WAIT", "10"))  # seconds to collect live data


def _load_token(path: Path = TOKENS_PATH) -> tuple[int, str, bool]:
    data = json.loads(path.read_text())
    accts = data.get("accounts", {})
    if not accts:
        raise RuntimeError("No accounts in tokens.json")
    for aid_str, meta in accts.items():
        if not bool(meta.get("is_live", meta.get("live", False))):
            return int(aid_str), meta["access_token"], False
    first_id, first_meta = next(iter(accts.items()))
    return int(first_id), first_meta["access_token"], bool(first_meta.get("is_live", False))


@dataclass(slots=True)
class TFContext:
    """Indicator snapshot for one timeframe."""
    period: str
    bars: int = 0
    close: float = 0.0
    ema9: float | None = None
    ema21: float | None = None
    sma50: float | None = None
    rsi14: float | None = None
    atr14: float | None = None
    macd: tuple[float, float, float] | None = None
    momentum: float | None = None

    @property
    def trend(self) -> str:
        """Bullish / Bearish / Neutral based on EMA9 vs EMA21."""
        if self.ema9 is None or self.ema21 is None:
            return "?"
        return "📈 BULL" if self.ema9 > self.ema21 else "📉 BEAR"

    @property
    def price_vs_ema9_pct(self) -> float:
        if self.ema9 is None or self.ema9 == 0:
            return 0.0
        return (self.close - self.ema9) / self.ema9 * 100


@dataclass(slots=True)
class MarketContext:
    symbol_id: int
    symbol_name: str
    timestamp: str = ""
    # Live microstructure
    bid: float = 0.0
    ask: float = 0.0
    spread: float = 0.0
    vwap: float | None = None
    ticks_1m: int = 0
    ticks_per_sec: float = 0.0
    # Order book
    book_bid_vol: float = 0.0
    book_ask_vol: float = 0.0
    book_imbalance: float = 0.0
    book_depth: int = 0
    # Timeframes
    tf: dict[str, TFContext] = field(default_factory=dict)

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2 if self.bid and self.ask else 0.0

    @property
    def directional_bias(self) -> str:
        """Aggregate bias across M1/M5/H1."""
        votes = []
        for p in ("M1", "M5", "H1"):
            ctx = self.tf.get(p)
            if ctx and ctx.ema9 and ctx.ema21:
                votes.append(1 if ctx.ema9 > ctx.ema21 else -1)
        if not votes:
            return "➡️  NEUTRAL"
        score = sum(votes) / len(votes)
        if score > 0.5:
            return "📈 STRONG BULL"
        if score > 0:
            return "📈 WEAK BULL"
        if score < -0.5:
            return "📉 STRONG BEAR"
        if score < 0:
            return "📉 WEAK BEAR"
        return "➡️  NEUTRAL"

    @property
    def expected_move_15m(self) -> float | None:
        """ATR-based expected absolute price move in next ~15 min.

        Uses M1 ATR (1-candle range) scaled to 15 candles.
        """
        m1 = self.tf.get("M1")
        if m1 and m1.atr14:
            return m1.atr14 * 3.87  # √15 scaling for 15 min
        return None

    @property
    def magnitude_score(self) -> str:
        """Low / Medium / High based on ATR vs recent price."""
        m1 = self.tf.get("M1")
        if not m1 or not m1.atr14 or m1.close == 0:
            return "?"
        pct = m1.atr14 / m1.close * 100
        if pct > 0.08:
            return "🔥 HIGH"
        if pct > 0.04:
            return "⚡ MEDIUM"
        return "🍃 LOW"


# ── Helpers ──────────────────────────────────────────────────────────────────

def _fmt_price(p: float, digits: int = 2) -> str:
    return f"{p:.{digits}f}"


def _now_ms() -> int:
    return int(time.time() * 1000)


async def _fetch_tf_bars(hub: CTraderHub, account_id: int, symbol_id: int, period: str) -> list[Bar]:
    """Fetch up to 200 bars for a single timeframe."""
    now = _now_ms()
    from_ts = now - 7 * 24 * 60 * 60 * 1000  # 1 week back (generous)
    try:
        bars = await hub.get_historical_bars(
            account_id, symbol_id, period, from_ts, now, count=200, is_live=False,
        )
        return bars
    except Exception as exc:
        print(f"    ⚠️  {period} bars failed: {exc}")
        return []


async def _build_tf_context(
    store: MarketDataStore, indicators: IndicatorService,
    symbol_id: int, period: str, bars: list[Bar],
) -> TFContext:
    """Store bars and compute indicators for one timeframe."""
    ctx = TFContext(period=period)
    if len(bars) < 30:
        return ctx

    ctx.bars = len(bars)
    ctx.close = bars[-1].close

    # Persist bars (overwrite period if re-run)
    bar_objs = [
        Bar(
            symbol_id=b.symbol_id, account_id=b.account_id, period=period,
            timestamp_ms=b.timestamp_ms, open=b.open, high=b.high,
            low=b.low, close=b.close, volume=b.volume, symbol_name=b.symbol_name,
        )
        for b in bars
    ]
    await store.store_bars(bar_objs)
    await store.flush()

    # Batch-compute key indicators
    try:
        ema9 = await indicators.compute_latest(symbol_id, period, "EMA", {"period": 9})
        ctx.ema9 = ema9.value if ema9 else None
    except Exception:
        pass
    try:
        ema21 = await indicators.compute_latest(symbol_id, period, "EMA", {"period": 21})
        ctx.ema21 = ema21.value if ema21 else None
    except Exception:
        pass
    try:
        sma50 = await indicators.compute_latest(symbol_id, period, "SMA", {"period": 50})
        ctx.sma50 = sma50.value if sma50 else None
    except Exception:
        pass
    try:
        rsi14 = await indicators.compute_latest(symbol_id, period, "RSI", {"period": 14})
        ctx.rsi14 = rsi14.value if rsi14 else None
    except Exception:
        pass
    try:
        atr14 = await indicators.compute_latest(symbol_id, period, "ATR", {"period": 14})
        ctx.atr14 = atr14.value if atr14 else None
    except Exception:
        pass
    try:
        macd = await indicators.compute_latest(symbol_id, period, "MACD", {"fast": 12, "slow": 26, "signal": 9})
        if macd and macd.values:
            ctx.macd = (
                macd.values.get("macd_line", 0.0),
                macd.values.get("signal_line", 0.0),
                macd.values.get("histogram", 0.0),
            )
    except Exception:
        pass
    try:
        mom = await indicators.compute_latest(symbol_id, period, "Momentum", {"period": 14})
        ctx.momentum = mom.value if mom else None
    except Exception:
        pass

    return ctx


# ── Main ─────────────────────────────────────────────────────────────────────

async def main() -> None:
    client_id = os.environ.get("CTRADER_CLIENT_ID", "")
    client_secret = os.environ.get("CTRADER_CLIENT_SECRET", "")
    if not client_id or not client_secret:
        print("ERROR: Set CTRADER_CLIENT_ID and CTRADER_CLIENT_SECRET")
        raise SystemExit(1)

    account_id, token, is_live = _load_token()
    hub = CTraderHub(client_id=client_id, client_secret=client_secret)
    await hub.add_account(account_id, token, is_live=is_live)
    await hub.connect_all()
    print(f"Connected → account {account_id} ({'LIVE' if is_live else 'DEMO'})")

    # Resolve symbol metadata
    conn = hub.get_connection(is_live)
    await conn.market_data.load_symbols(account_id, enrich_limit=300)
    sym_info = conn.market_data.get_symbol(SYMBOL_ID)
    sym_name = sym_info.name if sym_info else SYMBOL_NAME
    digits = sym_info.digits if sym_info else 2
    print(f"Symbol: {sym_name} (id={SYMBOL_ID}, digits={digits})")

    # ── 1. Subscribe & collect live microstructure ────────────────────────
    store = MarketDataStore(f"xau_ctx_{int(time.time())}.db")
    query = DataQueryService(store=store, live_ticks={}, live_books={}, bus=None)
    indicators = IndicatorService(store)

    md = conn.market_data
    await md.subscribe_spots(account_id, [SYMBOL_ID])
    try:
        await md.subscribe_depth(account_id, [SYMBOL_ID])
    except Exception as exc:
        print(f"  Depth sub warning: {exc}")

    # Light handler: build live order book + store depth events
    book = OrderBookBuilder(symbol_id=SYMBOL_ID, max_levels=20)

    async def _on_depth(event: Any) -> None:
        if isinstance(event, StreamEvent) and event.event_type in ("DEPTH", "DEPTH_DELETE"):
            payload = event.payload
            if isinstance(payload, dict):
                # Normalise camelCase → snake_case for book builder
                normalised = dict(payload)
                if "quoteId" in normalised:
                    normalised["quote_id"] = normalised.pop("quoteId")
                if "symbolId" in normalised:
                    normalised["symbol_id"] = normalised.pop("symbolId")
                book.apply_event(normalised)
                # Persist real quotes (not deletes) to store
                if normalised.get("type") != "DEPTH_DELETE":
                    try:
                        await store.store_depth_quote(DepthQuote(
                            quote_id=normalised.get("quote_id", 0),
                            symbol_id=normalised.get("symbol_id", SYMBOL_ID),
                            type=normalised.get("type", "BID"),
                            price=normalised.get("price", 0.0),
                            size=normalised.get("size", 0.0),
                            account_id=account_id,
                            timestamp_ms=_now_ms(),
                        ))
                    except Exception:
                        pass

    hub.on_event(_on_depth)

    # Brief live collection (just enough to seed depth + get a few ticks)
    print(f"Collecting live data for {LIVE_WAIT_S}s ...")
    for i in range(LIVE_WAIT_S * 2):
        await asyncio.sleep(0.5)
        if i == 4 and md.get_last_tick(SYMBOL_ID) is None:
            print("  ⏳ Still waiting for first tick...")

    tick = md.get_last_tick(SYMBOL_ID)
    if tick:
        await store.store_tick(tick)
    await store.flush()

    # Save final book snapshot
    # Save final book snapshot (only if we got depth events)
    snap = book.snapshot(_now_ms(), account_id)
    if snap.depth_levels > 0:
        await store.store_book_snapshot(
            symbol_id=snap.symbol_id, bids=snap.bids, asks=snap.asks,
            timestamp_ms=snap.timestamp_ms, account_id=snap.account_id,
        )
    await store.flush()

    # ── 2. Fetch multi-timeframe history concurrently ─────────────────────
    print("Fetching M1 / M5 / H1 bars ...")
    m1_bars, m5_bars, h1_bars = await asyncio.gather(
        _fetch_tf_bars(hub, account_id, SYMBOL_ID, "M1"),
        _fetch_tf_bars(hub, account_id, SYMBOL_ID, "M5"),
        _fetch_tf_bars(hub, account_id, SYMBOL_ID, "H1"),
    )
    print(f"  Received: M1={len(m1_bars)} M5={len(m5_bars)} H1={len(h1_bars)}")

    # ── 3. Build context ──────────────────────────────────────────────────
    ctx = MarketContext(symbol_id=SYMBOL_ID, symbol_name=sym_name)
    ctx.timestamp = datetime.now(timezone.utc).isoformat()

    # Live price
    if tick:
        ctx.bid = tick.bid
        ctx.ask = tick.ask
        ctx.spread = tick.ask - tick.bid

    # Tick stats (last 60s)
    now_ms = _now_ms()
    stats = await query.tick_statistics(SYMBOL_ID, now_ms - 60_000, now_ms)
    if stats:
        ctx.ticks_1m = stats.tick_count
        ctx.ticks_per_sec = stats.ticks_per_second
        ctx.vwap = stats.vwap

    # Order book
    book_snap = await query.current_book(SYMBOL_ID)
    if book_snap:
        ctx.book_bid_vol = book_snap.total_bid_volume
        ctx.book_ask_vol = book_snap.total_ask_volume
        ctx.book_imbalance = book_snap.imbalance
        ctx.book_depth = book_snap.depth_levels

    # Timeframe contexts
    ctx.tf["M1"] = await _build_tf_context(store, indicators, SYMBOL_ID, "M1", m1_bars)
    ctx.tf["M5"] = await _build_tf_context(store, indicators, SYMBOL_ID, "M5", m5_bars)
    ctx.tf["H1"] = await _build_tf_context(store, indicators, SYMBOL_ID, "H1", h1_bars)

    await hub.disconnect_all()

    # ── 4. Print report ───────────────────────────────────────────────────
    _print_report(ctx, digits)


def _print_report(ctx: MarketContext, digits: int) -> None:
    p = lambda v: _fmt_price(v, digits)

    print(f"\n{'═' * 62}")
    print(f"  🪙  XAUUSD MARKET CONTEXT  —  {ctx.timestamp}")
    print(f"{'═' * 62}")

    # ── Price microstructure ──
    print(f"\n  💰 PRICE  |  Bid {p(ctx.bid)}  Ask {p(ctx.ask)}  Spread {p(ctx.spread)}")
    if ctx.vwap:
        vwap_offset = (ctx.mid - ctx.vwap) / ctx.vwap * 100 if ctx.vwap else 0
        print(f"            Mid {p(ctx.mid)}  VWAP {p(ctx.vwap)}  ({vwap_offset:+.3f}%)")
    print(f"            Ticks/min {ctx.ticks_1m}  ({ctx.ticks_per_sec:.1f}/sec)")

    # ── Immediate direction signal ──
    print(f"\n  🧭 IMMEDIATE DIRECTION")
    m1 = ctx.tf.get("M1")
    if m1 and m1.ema9 and m1.ema21:
        bias = "BUY" if m1.ema9 > m1.ema21 else "SELL"
        dist = abs(m1.close - m1.ema9)
        print(f"     M1 EMA9({p(m1.ema9)}) vs EMA21({p(m1.ema21)})  →  {bias}")
        print(f"     Price distance from EMA9: {p(dist)}  ({m1.price_vs_ema9_pct:+.3f}%)")
    if m1 and m1.momentum is not None:
        print(f"     Momentum(14): {m1.momentum:+.4f}%")
    if m1 and m1.rsi14 is not None:
        rsi_state = "overbought" if m1.rsi14 > 70 else "oversold" if m1.rsi14 < 30 else "neutral"
        print(f"     RSI(14): {m1.rsi14:.1f}  ({rsi_state})")

    # ── Order book pressure ──
    print(f"\n  📚 ORDER-BOOK PRESSURE")
    print(f"     Bid Vol: {ctx.book_bid_vol:,.0f}   Ask Vol: {ctx.book_ask_vol:,.0f}")
    if ctx.book_bid_vol + ctx.book_ask_vol > 0:
        imbalance_pct = ctx.book_imbalance * 100
        lean = "BID heavy (supportive)" if imbalance_pct > 5 else "ASK heavy (resistive)" if imbalance_pct < -5 else "Balanced"
        print(f"     Imbalance: {imbalance_pct:+.1f}%  →  {lean}")
    print(f"     Depth levels: {ctx.book_depth}")

    # ── Multi-timeframe alignment ──
    print(f"\n  📊 MULTI-TIMEFRAME TREND")
    for period in ("M1", "M5", "H1"):
        tf = ctx.tf.get(period)
        if not tf or tf.bars == 0:
            print(f"     {period:3s}  —  no data")
            continue
        ema_str = f"EMA9={p(tf.ema9)} EMA21={p(tf.ema21)}" if tf.ema9 and tf.ema21 else "—"
        sma_str = f"SMA50={p(tf.sma50)}" if tf.sma50 else "—"
        rsi_str = f"RSI={tf.rsi14:.1f}" if tf.rsi14 else "—"
        atr_str = f"ATR={p(tf.atr14)}" if tf.atr14 else "—"
        print(f"     {period:3s}  {tf.trend:10s}  |  {ema_str}  |  {sma_str}  |  {rsi_str}  |  {atr_str}")

    # ── Magnitude estimate ──
    print(f"\n  ⚡ EXPECTED MAGNITUDE")
    exp = ctx.expected_move_15m
    m1_atr = m1.atr14 if m1 else None
    if exp and ctx.mid:
        up = ctx.mid + exp
        dn = ctx.mid - exp
        print(f"     M1 ATR(14):      {p(m1_atr)}  ({m1_atr / ctx.mid * 100:.3f}% of price)")
        print(f"     Expected ±15m:   {p(exp)}  ({exp / ctx.mid * 100:.3f}%)")
        print(f"     Range estimate:  {p(dn)}  –  {p(up)}")
        print(f"     Vol regime:      {ctx.magnitude_score}")
    else:
        print(f"     (insufficient bar data for ATR)")

    # ── Summary verdict ──
    print(f"\n{'─' * 62}")
    print(f"  🎯 VERDICT:  {ctx.directional_bias}  |  Mag: {ctx.magnitude_score}")
    print(f"{'═' * 62}\n")


if __name__ == "__main__":
    asyncio.run(main())
