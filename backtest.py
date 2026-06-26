"""
Backtester for the EMA crossover + ADX regime filter strategy.

Candles are cached locally in cache/<SYMBOL>_<INTERVAL>.json.
On each run only new candles are downloaded.

Usage:
    python backtest.py                    # backtest all symbols in SYMBOLS list
    python backtest.py --symbol ETHUSDT   # specific symbol
    python backtest.py --compare          # with vs without ADX filter
    python backtest.py --no-filter        # disable ADX filter
    python backtest.py --adx-min 18       # override ADX threshold
    python backtest.py --sweep            # test ADX thresholds 5-35, rank by Sharpe
    python backtest.py --csv data.csv     # use local OHLCV CSV
    python backtest.py --refresh          # ignore cache, re-download everything
"""

import argparse
import json
import pathlib
import time
from datetime import datetime

import pandas as pd
import requests

import config
from config import SYMBOLS, TIMEFRAME, LEVERAGE, RISK_PER_TRADE, REST_BASE

CACHE_DIR = pathlib.Path(__file__).parent / "cache"


# ── Cache helpers ─────────────────────────────────────────────────────────────

def _cache_path(symbol: str, interval: str) -> pathlib.Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return CACHE_DIR / f"{symbol}_{interval}.json"


def _load_cache(symbol: str, interval: str) -> list[dict]:
    path = _cache_path(symbol, interval)
    if not path.exists():
        return []
    try:
        return json.loads(path.read_text())
    except Exception:
        return []


def _save_cache(symbol: str, interval: str, candles: list[dict]) -> None:
    try:
        _cache_path(symbol, interval).write_text(json.dumps(candles))
    except Exception as e:
        print(f"  Warning: cache write failed: {e}")


def _interval_to_seconds(interval: str) -> int:
    return {
        "1min": 60, "5min": 300, "15min": 900, "30min": 1800,
        "1hour": 3600, "2hour": 7200, "4hour": 14400,
        "6hour": 21600, "12hour": 43200, "1day": 86400,
    }.get(interval, 14400)


def _fetch_raw(symbol: str, interval: str, begin_time: int = None) -> list[dict]:
    """Single CoinEx API call (up to 1000 candles). begin_time is in Unix seconds."""
    params = {"market": symbol, "period": interval, "limit": 1000}
    if begin_time is not None:
        params["begin_time"] = begin_time
    r = requests.get(REST_BASE + "/futures/kline", params=params, timeout=15)
    r.raise_for_status()
    raw = r.json()
    if raw.get("code") != 0:
        raise RuntimeError(f"CoinEx error: {raw.get('message')}")
    candles = [
        {
            "ts":     int(c["created_at"]) // 1000,
            "open":   float(c["open"]),
            "close":  float(c["close"]),
            "high":   float(c["high"]),
            "low":    float(c["low"]),
            "volume": float(c["volume"]),
        }
        for c in raw.get("data", [])
    ]
    candles.sort(key=lambda x: x["ts"])
    return candles


# ── Public fetch function (cached) ────────────────────────────────────────────

def fetch_history(symbol: str, interval: str, days: int = 180,
                  refresh: bool = False) -> list[dict]:
    """
    Return candles for symbol/interval, using cache where possible.
    Only downloads candles newer than the last cached timestamp.
    Pass refresh=True to ignore cache and re-fetch everything.
    """
    if not refresh:
        cached = _load_cache(symbol, interval)
    else:
        cached = []

    if not cached:
        label = "no cache" if not refresh else "refresh requested"
        print(f"  {symbol}: {label} — fetching up to 1000 candles...")
        candles = _fetch_raw(symbol, interval)
        _save_cache(symbol, interval, candles)
        if candles:
            print(f"  {symbol}: cached {len(candles)} candles  "
                  f"({datetime.fromtimestamp(candles[0]['ts']).date()} → "
                  f"{datetime.fromtimestamp(candles[-1]['ts']).date()})")
        return candles

    last_ts      = cached[-1]["ts"]
    candle_secs  = _interval_to_seconds(interval)
    candles_behind = max(0, (int(time.time()) - last_ts) // candle_secs)

    if candles_behind == 0:
        print(f"  {symbol}: cache up to date  "
              f"({len(cached)} candles, last {datetime.fromtimestamp(last_ts).date()})")
        return cached

    print(f"  {symbol}: cache={len(cached)} candles to "
          f"{datetime.fromtimestamp(last_ts).date()}, "
          f"fetching ~{candles_behind} new...")
    new = _fetch_raw(symbol, interval, begin_time=last_ts)

    if not new:
        print(f"  {symbol}: no new candles returned — using cache")
        return cached

    # Merge old + new; dict-keyed by ts deduplicates the boundary candle
    merged = {c["ts"]: c for c in cached}
    merged.update({c["ts"]: c for c in new})
    candles = sorted(merged.values(), key=lambda x: x["ts"])
    _save_cache(symbol, interval, candles)
    added = len(candles) - len(cached)
    print(f"  {symbol}: {len(candles)} candles total  "
          f"(+{added} new, last {datetime.fromtimestamp(candles[-1]['ts']).date()})")
    return candles


def fetch_training_history(symbol: str, interval: str = None,
                           pages: int = None) -> list[dict]:
    """
    Fetch up to `pages × 1000` candles going backwards from today.
    Used by the AI trainer to obtain multi-year history.
    Merges with and updates the standard backtest cache.
    """
    interval = interval or config.TIMEFRAME
    pages    = pages    or config.AI_HISTORY_PAGES

    cached  = _load_cache(symbol, interval)
    store   = {c["ts"]: c for c in cached}

    # ── Pull new candles forward from cache edge ──────────────────
    last_ts = max(store, default=None)
    if last_ts:
        new_fwd = _fetch_raw(symbol, interval, begin_time=last_ts)
        for c in new_fwd:
            store[c["ts"]] = c

    # ── Pull old candles backward until we have enough pages ──────
    # CoinEx only supports begin_time (not end_time), so we calculate the
    # start of each backwards page as: oldest_known - 1000 × candle_seconds
    candle_secs = _interval_to_seconds(interval)
    for _ in range(pages):
        oldest_ts = min(store, default=None)
        if oldest_ts is None:
            page = _fetch_raw(symbol, interval)
        else:
            begin = oldest_ts - 1000 * candle_secs
            page  = _fetch_raw(symbol, interval, begin_time=begin)
        if not page:
            break
        added = sum(1 for c in page if c["ts"] not in store)
        for c in page:
            store[c["ts"]] = c
        if added == 0:
            break   # no new (older) candles returned — stop paging
        time.sleep(0.15)   # gentle on the API

    candles = sorted(store.values(), key=lambda x: x["ts"])
    _save_cache(symbol, interval, candles)
    return candles


# ── Backtest engine ───────────────────────────────────────────────────────────

def run_backtest(candles: list[dict], initial_balance: float = 1000.0,
                 use_regime_filter: bool = True, adx_min: float = None,
                 strategy_name: str = None, symbol: str = None) -> dict:
    from strategies import get_strategy
    from strategies.ai_strategy import AIStrategy
    strat = get_strategy(strategy_name or config.STRATEGY)

    # Temporarily override ADX threshold for the sweep feature
    _orig_adx = config.ADX_TREND_MIN
    if adx_min is not None:
        config.ADX_TREND_MIN = adx_min

    # AI strategy needs priming so build_dataframe() attaches feature columns
    if isinstance(strat, AIStrategy):
        if not symbol:
            print("  ⚠️  AI strategy backtest: pass symbol= for correct model lookup.")
        sym = symbol or "UNKNOWN"
        from ai import model_store as _ms
        if not _ms.exists(sym):
            print(f"  ⚠️  No AI model for {sym}. Train first: python -c \"from ai.trainer import train_symbol; train_symbol('{sym}')\"")
        print(f"  ℹ️  AI backtest uses the CURRENT model — results may overfit if model was trained on these candles.")
        AIStrategy.prime(sym)

    df = strat.build_dataframe(candles)
    df = df.dropna().reset_index(drop=True)

    balance = initial_balance
    peak_balance = initial_balance
    position = None
    trades = []
    equity_curve = []
    filtered_count = 0

    for i in range(1, len(df)):
        window = df.iloc[: i + 1]
        price  = window.iloc[-1]["close"]
        high   = window.iloc[-1]["high"]
        low    = window.iloc[-1]["low"]

        if position:
            stop_hit = (
                (position["side"] == "long"  and low  <= position["stop"]) or
                (position["side"] == "short" and high >= position["stop"])
            )
            if stop_hit:
                exit_price = position["stop"]
                pnl = (
                    (exit_price - position["entry"]) * position["qty"]
                    if position["side"] == "long"
                    else (position["entry"] - exit_price) * position["qty"]
                ) * LEVERAGE
                balance += pnl
                trades.append({
                    "entry_ts":   position["entry_ts"],
                    "exit_ts":    window.iloc[-1]["ts"],
                    "side":       position["side"],
                    "entry":      position["entry"],
                    "exit":       exit_price,
                    "qty":        position["qty"],
                    "pnl":        pnl,
                    "exit_reason": "stop",
                })
                position = None

        sig = strat.get_signal(window)

        if position and sig not in ("flat", position["side"]):
            exit_price = price
            pnl = (
                (exit_price - position["entry"]) * position["qty"]
                if position["side"] == "long"
                else (position["entry"] - exit_price) * position["qty"]
            ) * LEVERAGE
            balance += pnl
            trades.append({
                "entry_ts":   position["entry_ts"],
                "exit_ts":    window.iloc[-1]["ts"],
                "side":       position["side"],
                "entry":      position["entry"],
                "exit":       exit_price,
                "qty":        position["qty"],
                "pnl":        pnl,
                "exit_reason": "signal",
            })
            position = None

        if not position and sig in ("long", "short"):
            if use_regime_filter and not strat.is_trending(window):
                filtered_count += 1
            else:
                stop_price = strat.get_stop_price(window, sig)
                stop_dist  = abs(price - stop_price)
                if stop_dist > 0:
                    qty = (balance * RISK_PER_TRADE) / stop_dist
                    position = {
                        "side":     sig,
                        "entry":    price,
                        "stop":     stop_price,
                        "qty":      qty,
                        "entry_ts": window.iloc[-1]["ts"],
                    }

        if balance > peak_balance:
            peak_balance = balance
        equity_curve.append({"ts": window.iloc[-1]["ts"], "equity": balance})

    config.ADX_TREND_MIN = _orig_adx  # restore after potential override
    return {
        "trades":          trades,
        "equity_curve":    equity_curve,
        "final_balance":   balance,
        "peak_balance":    peak_balance,
        "initial_balance": initial_balance,
        "filtered_count":  filtered_count,
        "strategy_name":   strat.name,
    }


def _calc_metrics(result: dict) -> dict:
    trades  = result["trades"]
    initial = result["initial_balance"]
    final   = result["final_balance"]
    peak    = result["peak_balance"]
    pnls    = [t["pnl"] for t in trades]
    winners = [p for p in pnls if p > 0]
    losers  = [p for p in pnls if p <= 0]
    eq      = pd.DataFrame(result["equity_curve"])
    eq["ret"] = eq["equity"].pct_change().dropna()
    sharpe  = (eq["ret"].mean() / eq["ret"].std() * (365 ** 0.5)) if eq["ret"].std() > 0 else 0
    min_eq  = min(e["equity"] for e in result["equity_curve"])
    return {
        "trades":        len(trades),
        "stopped":       len([t for t in trades if t["exit_reason"] == "stop"]),
        "filtered":      result.get("filtered_count", 0),
        "win_rate":      len(winners) / len(trades) * 100 if trades else 0,
        "avg_win":       sum(winners) / len(winners) if winners else 0,
        "avg_loss":      sum(losers)  / len(losers)  if losers  else 0,
        "profit_factor": sum(winners) / abs(sum(losers)) if losers else float("inf"),
        "total_return":  (final / initial - 1) * 100,
        "final":         final,
        "initial":       initial,
        "max_dd":        (peak - min_eq) / peak * 100,
        "sharpe":        sharpe,
        "first_ts":      trades[0]["entry_ts"] if trades else 0,
        "last_ts":       trades[-1]["exit_ts"] if trades else 0,
        "last_trades":   trades[-10:],
    }


def print_report(result: dict, symbol: str, label: str = "") -> None:
    trades = result["trades"]
    if not trades:
        print(f"  {symbol}: no trades executed.")
        return

    m     = _calc_metrics(result)
    title = f"BACKTEST REPORT  |  {symbol}  {TIMEFRAME}"
    if label:
        title += f"  [{label}]"

    print("\n" + "=" * 56)
    print(f"  {title}")
    print("=" * 56)
    print(f"  Period:         {datetime.fromtimestamp(m['first_ts']).date()} → "
          f"{datetime.fromtimestamp(m['last_ts']).date()}")
    print(f"  Trades:         {m['trades']}  ({m['stopped']} stopped out"
          + (f", {m['filtered']} filtered by ADX)" if m["filtered"] else ")"))
    print(f"  Win rate:       {m['win_rate']:.1f}%")
    print(f"  Avg win:        ${m['avg_win']:.2f}" if m["avg_win"] else "  Avg win:        —")
    print(f"  Avg loss:       ${m['avg_loss']:.2f}" if m["avg_loss"] else "  Avg loss:       —")
    print(f"  Profit factor:  {m['profit_factor']:.2f}")
    print(f"  Total return:   {m['total_return']:+.1f}%  (${m['initial']:.0f} → ${m['final']:.2f})")
    print(f"  Max drawdown:   {m['max_dd']:.1f}%")
    print(f"  Sharpe ratio:   {m['sharpe']:.2f}")
    print("=" * 56)

    print("\nLast 10 trades:")
    print(f"  {'Date':<12} {'Side':<6} {'Entry':>10} {'Exit':>10} {'PnL':>10} {'Reason'}")
    for t in m["last_trades"]:
        date = datetime.fromtimestamp(t["exit_ts"]).strftime("%Y-%m-%d")
        print(f"  {date:<12} {t['side']:<6} {t['entry']:>10.2f} {t['exit']:>10.2f}"
              f" {t['pnl']:>+10.2f}  {t['exit_reason']}")


def sweep_adx(candles: list[dict], symbol: str, initial_balance: float = 1000.0,
              strategy_name: str = None) -> None:
    thresholds = list(range(5, 36, 2))
    rows = []

    for adx_min in thresholds:
        r = run_backtest(candles, initial_balance=initial_balance,
                         use_regime_filter=True, adx_min=adx_min,
                         strategy_name=strategy_name, symbol=symbol)
        if not r["trades"]:
            continue
        m = _calc_metrics(r)
        rows.append({
            "adx_min":    adx_min,
            "trades":     m["trades"],
            "filtered":   m["filtered"],
            "win_pct":    m["win_rate"],
            "return_pct": m["total_return"],
            "max_dd":     m["max_dd"],
            "sharpe":     m["sharpe"],
            "pf":         m["profit_factor"],
        })

    if not rows:
        print("No trades in any configuration.")
        return

    r0 = run_backtest(candles, initial_balance=initial_balance,
                      use_regime_filter=False, strategy_name=strategy_name, symbol=symbol)
    m0 = _calc_metrics(r0)

    rows.sort(key=lambda x: x["sharpe"], reverse=True)
    best_adx = rows[0]["adx_min"]

    print(f"\n{'=' * 76}")
    print(f"  ADX THRESHOLD SWEEP  |  {symbol}  {TIMEFRAME}  |  ranked by Sharpe ratio")
    print(f"{'=' * 76}")
    print(f"  {'ADX':>5}  {'Trades':>7}  {'Filt':>5}  {'Win%':>6}  "
          f"{'Return':>8}  {'MaxDD':>7}  {'Sharpe':>7}  {'PF':>5}")
    print(f"  {'-'*5}  {'-'*7}  {'-'*5}  {'-'*6}  {'-'*8}  {'-'*7}  {'-'*7}  {'-'*5}")

    for row in rows:
        marker = " ◄ BEST" if row["adx_min"] == best_adx else ""
        pf_str = f"{row['pf']:.2f}" if row["pf"] != float("inf") else "  inf"
        print(f"  {row['adx_min']:>5}  {row['trades']:>7}  {row['filtered']:>5}  "
              f"{row['win_pct']:>5.1f}%  {row['return_pct']:>+7.1f}%  "
              f"{row['max_dd']:>6.1f}%  {row['sharpe']:>7.2f}  {pf_str:>5}{marker}")

    pf0 = f"{m0['profit_factor']:.2f}" if m0["profit_factor"] != float("inf") else "  inf"
    print(f"  {'off':>5}  {m0['trades']:>7}  {'—':>5}  {m0['win_rate']:>5.1f}%  "
          f"{m0['total_return']:>+7.1f}%  {m0['max_dd']:>6.1f}%  {m0['sharpe']:>7.2f}  "
          f"{pf0:>5}  (no filter)")
    print(f"{'=' * 76}")
    print(f"\n  Best ADX threshold: {best_adx}  "
          f"(Sharpe {rows[0]['sharpe']:.2f}, return {rows[0]['return_pct']:+.1f}%, "
          f"drawdown {rows[0]['max_dd']:.1f}%)")
    print(f"  Update config.py:  ADX_TREND_MIN = {best_adx}\n")


def _summary_table(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda r: r["sharpe"], reverse=True)
    print(f"\n{'=' * 72}")
    print(f"  SUMMARY — all symbols  |  {TIMEFRAME}  |  ranked by Sharpe")
    print(f"{'=' * 72}")
    print(f"  {'Symbol':<12} {'Trades':>7} {'Win%':>6} {'Return':>8} "
          f"{'MaxDD':>7} {'Sharpe':>7} {'PF':>6}")
    print(f"  {'-'*12} {'-'*7} {'-'*6} {'-'*8} {'-'*7} {'-'*7} {'-'*6}")
    for r in rows:
        pf = f"{r['pf']:.2f}" if r["pf"] != float("inf") else " inf"
        print(f"  {r['symbol']:<12} {r['trades']:>7} {r['win_pct']:>5.1f}% "
              f"{r['ret']:>+7.1f}% {r['dd']:>6.1f}% {r['sharpe']:>7.2f} {pf:>6}")
    print(f"{'=' * 72}\n")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol",    default=None,  help="Test one symbol only (e.g. BTC)")
    parser.add_argument("--balance",   type=float, default=1000.0, help="Starting balance per symbol")
    parser.add_argument("--no-filter", action="store_true", help="Disable ADX filter")
    parser.add_argument("--compare",   action="store_true", help="With vs without ADX filter")
    parser.add_argument("--sweep",     action="store_true", help="Sweep ADX thresholds 5-35")
    parser.add_argument("--adx-min",   type=float, default=None, help="Override ADX threshold")
    parser.add_argument("--csv",       default=None, help="Local OHLCV CSV (single symbol only)")
    parser.add_argument("--refresh",   action="store_true", help="Ignore cache, re-download all candles")
    parser.add_argument("--strategy",  default=None, help="Strategy: ema_crossover | macd_crossover (or alias: ema | macd)")
    args = parser.parse_args()

    if args.strategy:
        from strategies import resolve_name
        resolved = resolve_name(args.strategy)
        if not resolved:
            print(f"Unknown strategy '{args.strategy}'. Available: ema_crossover, macd_crossover")
            return
        config.STRATEGY = resolved
        print(f"Strategy override: {resolved}")

    use_filter = not args.no_filter

    if args.symbol:
        arg = args.symbol.upper()
        symbols = [s for s in SYMBOLS if s.startswith(arg) or arg == s]
        if not symbols:
            print(f"Symbol '{args.symbol}' not in SYMBOLS list.")
            return
    else:
        symbols = SYMBOLS

    summary_rows = []

    for symbol in symbols:
        print(f"\n{'━' * 56}")
        print(f"  {symbol}")
        print(f"{'━' * 56}")

        if args.csv and len(symbols) == 1:
            df_csv = pd.read_csv(args.csv)
            candles = df_csv.to_dict("records")
        else:
            candles = fetch_history(symbol, TIMEFRAME, refresh=args.refresh)

        if len(candles) < 60:
            print(f"  Not enough data ({len(candles)} candles) — skipping.")
            continue

        if args.sweep:
            sweep_adx(candles, symbol=symbol, initial_balance=args.balance,
                      strategy_name=config.STRATEGY)
            continue

        if args.compare:
            lbl = f"ADX≥{int(args.adx_min)}" if args.adx_min else "ADX filter"
            r_filtered = run_backtest(candles, initial_balance=args.balance,
                                      use_regime_filter=True, adx_min=args.adx_min,
                                      strategy_name=config.STRATEGY, symbol=symbol)
            r_raw = run_backtest(candles, initial_balance=args.balance,
                                 use_regime_filter=False, strategy_name=config.STRATEGY,
                                 symbol=symbol)
            print_report(r_filtered, symbol=symbol, label=lbl)
            print_report(r_raw,      symbol=symbol, label="no filter")
            result = r_filtered
        else:
            result = run_backtest(candles, initial_balance=args.balance,
                                  use_regime_filter=use_filter, adx_min=args.adx_min,
                                  strategy_name=config.STRATEGY, symbol=symbol)
            lbl = (f"ADX≥{int(args.adx_min)}" if args.adx_min
                   else ("ADX filter" if use_filter else "no filter"))
            print_report(result, symbol=symbol, label=lbl)

        if result["trades"] and not args.sweep:
            m = _calc_metrics(result)
            summary_rows.append({
                "symbol":  symbol,
                "trades":  m["trades"],
                "win_pct": m["win_rate"],
                "ret":     m["total_return"],
                "dd":      m["max_dd"],
                "sharpe":  m["sharpe"],
                "pf":      m["profit_factor"],
            })

    if len(summary_rows) > 1:
        _summary_table(summary_rows)


if __name__ == "__main__":
    main()
