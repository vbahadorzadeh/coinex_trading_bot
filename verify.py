"""
Pre-flight check — tests every component without placing any orders.
Run this before starting the live bot.
"""

import sys
from config import SYMBOLS, TIMEFRAME, LEVERAGE, ADX_TREND_MIN, EMA_FAST, EMA_SLOW
SYMBOL = SYMBOLS[0]


def check(label: str, ok: bool, detail: str = "") -> bool:
    status = "  OK" if ok else "FAIL"
    line = f"  [{status}]  {label}"
    if detail:
        line += f"  —  {detail}"
    print(line)
    return ok


def section(title: str) -> None:
    print(f"\n── {title} {'─' * (50 - len(title))}")


def main():
    all_ok = True

    print("=" * 56)
    print("  TRADING BOT — PRE-FLIGHT VERIFICATION")
    print("=" * 56)

    # ── 1. Config ────────────────────────────────────────────
    section("Config")
    from config import API_KEY, API_SECRET, TELEGRAM_TOKEN, TELEGRAM_CHAT_ID
    all_ok &= check("API key set",    bool(API_KEY),          API_KEY[:6] + "…" if API_KEY else "MISSING")
    all_ok &= check("API secret set", bool(API_SECRET),       API_SECRET[:6] + "…" if API_SECRET else "MISSING")
    all_ok &= check("Telegram token", bool(TELEGRAM_TOKEN),   TELEGRAM_TOKEN[:10] + "…" if TELEGRAM_TOKEN else "MISSING")
    all_ok &= check("Telegram chatID",bool(TELEGRAM_CHAT_ID), TELEGRAM_CHAT_ID if TELEGRAM_CHAT_ID else "MISSING")
    print(f"\n  Strategy: {SYMBOL}  |  TF: {TIMEFRAME}  |  Leverage: {LEVERAGE}x")
    print(f"  EMA {EMA_FAST}/{EMA_SLOW}  |  ADX min: {ADX_TREND_MIN}")

    # ── 2. CoinEx API ────────────────────────────────────────
    section("CoinEx API")
    try:
        import exchange
        price = exchange.get_mark_price(SYMBOL)
        all_ok &= check("Fetch mark price", True, f"${price:,.2f}")
    except Exception as e:
        all_ok &= check("Fetch mark price", False, str(e))

    try:
        balance = exchange.get_account_balance("USDT")
        all_ok &= check("Fetch USDT balance", True, f"${balance:,.2f} available")
    except Exception as e:
        all_ok &= check("Fetch USDT balance", False, str(e))

    try:
        candles = exchange.get_klines(SYMBOL, TIMEFRAME, limit=60)
        all_ok &= check("Fetch klines", len(candles) >= 55, f"{len(candles)} candles returned")
    except Exception as e:
        all_ok &= check("Fetch klines", False, str(e))
        candles = []

    try:
        pos = exchange.get_position(SYMBOL)
        if pos:
            side  = pos.get("side", "?")
            amt   = pos.get("amount", "?")
            upnl  = pos.get("unrealized_pnl", "?")
            all_ok &= check("Open position", True, f"{side} {amt} BTC  unrealised PnL: {upnl}")
        else:
            all_ok &= check("Open position", True, "none (flat)")
    except Exception as e:
        all_ok &= check("Open position", False, str(e))

    # ── 3. Strategy signal ───────────────────────────────────
    section("Strategy signal (dry run — no orders placed)")
    if candles:
        try:
            import strategy
            df = strategy.build_dataframe(candles)
            signal  = strategy.get_signal(df)
            trending = strategy.is_trending(df)
            last    = df.iloc[-1]
            adx_val = last["adx"]
            ema_f   = last["ema_fast"]
            ema_s   = last["ema_slow"]

            print(f"\n  EMA {EMA_FAST}:  {ema_f:,.2f}")
            print(f"  EMA {EMA_SLOW}:  {ema_s:,.2f}")
            print(f"  ADX:    {adx_val:.2f}  (min={ADX_TREND_MIN}  →  {'TRENDING' if trending else 'CHOPPY — filter active'})")
            print(f"  Signal: {signal.upper()}")

            if signal != "flat":
                stop = strategy.get_stop_price(df, signal)
                dist = abs(price - stop)
                import risk
                qty = risk.position_size_btc(balance, dist, price)
                print(f"\n  If a trade were placed right now:")
                print(f"    Side:   {signal.upper()}")
                print(f"    Entry:  ${price:,.2f}")
                print(f"    Stop:   ${stop:,.2f}  (dist ${dist:,.2f})")
                print(f"    Qty:    {qty:.6f} BTC  (~${qty*price:,.2f} notional)")
                if not trending:
                    print(f"    ⚠  ADX filter would BLOCK this entry (ADX {adx_val:.1f} < {ADX_TREND_MIN})")
            all_ok &= check("Strategy computed", True, f"signal={signal}  ADX={adx_val:.1f}")
        except Exception as e:
            all_ok &= check("Strategy computed", False, str(e))

    # ── 4. Telegram ──────────────────────────────────────────
    section("Telegram")
    try:
        import telegram_notify as tg
        tg.send("✅ <b>Bot verification passed</b> — pre-flight check complete.")
        all_ok &= check("Send test message", True, "check your Telegram")
    except Exception as e:
        all_ok &= check("Send test message", False, str(e))

    # ── Summary ──────────────────────────────────────────────
    print("\n" + "=" * 56)
    if all_ok:
        print("  ALL CHECKS PASSED — safe to run: python3 bot.py")
    else:
        print("  SOME CHECKS FAILED — fix the above before going live")
    print("=" * 56 + "\n")
    sys.exit(0 if all_ok else 1)


if __name__ == "__main__":
    main()
