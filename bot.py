import time
import threading
import logging
from datetime import datetime, timezone, timedelta

import math
import config
import exchange
import risk
import telegram_notify as tg
import telegram_bot
import users as users_module
from state import BotState
from users import UserRecord
from config import TIMEFRAME
from strategies.ai_strategy import AIStrategy, pop_training_requests

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger(__name__)

# dict[chat_id -> dict[symbol -> BotState]]
all_user_states: dict[int, dict[str, BotState]] = {}


def _get_user_states(user: UserRecord) -> dict[str, BotState]:
    if user.chat_id not in all_user_states:
        all_user_states[user.chat_id] = {s: BotState(s) for s in user.effective_symbols()}
    return all_user_states[user.chat_id]


def run_cycle(symbol: str, state: BotState, user: UserRecord) -> None:
    dry = user.dry_run
    tag = "[PAPER]" if dry else ""
    cid = user.chat_id
    k, s = user.api_key, user.api_secret   # per-user credentials

    try:
        strat   = state.strategy
        candles = exchange.get_klines(symbol, TIMEFRAME, limit=200)

        # Give AI strategy the per-cycle context it needs (no-op for other strategies)
        if isinstance(strat, AIStrategy):
            from ai import news_cache
            try:
                snap = exchange.get_market_snapshot(symbol)
                funding_rate = snap["funding_rate"]
            except Exception:
                funding_rate = 0.0
            AIStrategy.prime(
                symbol,
                fg_score=news_cache.get_fear_greed(),
                funding_rate=funding_rate,
                ai_confidence=getattr(user, "ai_confidence", None),
            )

        df     = strat.build_dataframe(candles)
        price  = exchange.get_mark_price(symbol)
        signal = strat.get_signal(df)
        ai_note = AIStrategy.get_explanation() if isinstance(strat, AIStrategy) else None
        last_row  = df.iloc[-1]
        last_high = float(last_row["high"])
        last_low  = float(last_row["low"])
        try:
            adx_val = float(last_row["adx"])
            if math.isnan(adx_val):
                adx_val = 0.0
        except (KeyError, TypeError, ValueError):
            adx_val = 0.0

        if dry:
            with state.lock:
                balance = state.dry_run_balance
        else:
            balance = exchange.get_account_balance("USDT", api_key=k, api_secret=s)

        with state.lock:
            state.last_price      = price
            state.last_balance    = balance
            state.last_adx        = adx_val
            state.last_signal     = signal
            state.last_cycle_time = datetime.now()
            if balance > state.peak_balance:
                state.peak_balance = balance

        log.info(f"[{user.chat_id}:{symbol}]{tag} price={price:.2f}  "
                 f"bal={balance:.2f}  sig={signal}  ADX={adx_val:.1f}  pos={state.current_side}")

        # ── Drawdown guard ───────────────────────────────────────────────────
        with state.lock:
            peak = state.peak_balance
        if peak > 0 and (peak - balance) / peak >= config.MAX_DRAWDOWN:
            if not state.halted:
                with state.lock:
                    state.halted = True
                tg.bot_halted(balance, peak, chat_id=cid)
                log.warning(f"[{user.chat_id}:{symbol}]{tag} MAX DRAWDOWN — halted")
            return

        if peak > 0 and (peak - balance) / peak >= 0.05:
            tg.drawdown_warning(balance, peak, chat_id=cid)

        # ── Paper stop check ─────────────────────────────────────────────────
        if dry:
            with state.lock:
                cur_side = state.current_side
                stop_p   = state.dry_run_stop
                ep       = state.entry_price
                eq       = state.entry_qty

            if cur_side != "flat" and stop_p > 0:
                hit = (cur_side == "long"  and last_low  <= stop_p) or \
                      (cur_side == "short" and last_high >= stop_p)
                if hit:
                    pnl = ((stop_p - ep) * eq if cur_side == "long"
                           else (ep - stop_p) * eq) * user.eff_leverage
                    with state.lock:
                        state.dry_run_balance += pnl
                        state.current_side     = "flat"
                        state.entry_price      = 0.0
                        state.entry_qty        = 0.0
                        state.entry_time       = None
                        state.dry_run_stop     = 0.0
                        state.session_pnl     += pnl
                        state.session_trades  += 1
                    tg.trade_closed(symbol, cur_side, ep, stop_p, eq, chat_id=cid, dry_run=True)
                    log.info(f"[{user.chat_id}:{symbol}][PAPER] Stop hit  pnl={pnl:+.2f}")

        # ── Close on opposite signal ─────────────────────────────────────────
        with state.lock:
            current_side = state.current_side
            entry_price  = state.entry_price
            entry_qty    = state.entry_qty

        if current_side != "flat" and signal not in ("flat", current_side):
            if dry:
                pnl = ((price - entry_price) * entry_qty
                       if current_side == "long"
                       else (entry_price - price) * entry_qty) * user.eff_leverage
                with state.lock:
                    state.dry_run_balance += pnl
                    state.current_side     = "flat"
                    state.entry_price      = 0.0
                    state.entry_qty        = 0.0
                    state.entry_time       = None
                    state.dry_run_stop     = 0.0
                    state.session_pnl     += pnl
                    state.session_trades  += 1
                tg.trade_closed(symbol, current_side, entry_price, price, entry_qty,
                                chat_id=cid, dry_run=True)
            else:
                close_side = "sell" if current_side == "long" else "buy"
                pos = exchange.get_position(symbol, api_key=k, api_secret=s)
                if pos:
                    qty = float(pos.get("amount", 0))
                    exchange.cancel_all_stop_orders(symbol, api_key=k, api_secret=s)
                    exchange.place_market_order(symbol, close_side, qty, api_key=k, api_secret=s)
                    pnl = ((price - entry_price) * qty
                           if current_side == "long"
                           else (entry_price - price) * qty) * user.eff_leverage
                    tg.trade_closed(symbol, current_side, entry_price, price, qty, chat_id=cid)
                    with state.lock:
                        state.current_side   = "flat"
                        state.entry_price    = 0.0
                        state.entry_qty      = 0.0
                        state.entry_time     = None
                        state.session_pnl   += pnl
                        state.session_trades += 1

        # ── Skip if paused, no signal, or already in position ────────────────
        with state.lock:
            paused       = state.paused
            current_side = state.current_side

        if paused:
            return

        if signal == "flat" or current_side != "flat":
            return

        if not strat.is_trending(df, adx_min=user.eff_adx_min):
            log.info(f"[{user.chat_id}:{symbol}]{tag} ADX={adx_val:.1f} — skipping")
            return

        # ── Open new position ────────────────────────────────────────────────
        stop_price    = strat.get_stop_price(df, signal, atr_mult=user.eff_atr_stop_mult)
        stop_distance = abs(price - stop_price)

        if stop_distance < 1:
            return

        qty = risk.position_size_btc(
            balance, stop_distance, price,
            risk_pct=user.eff_risk_per_trade,
            min_usd=user.eff_min_position_usd,
            max_usd=user.eff_max_position_usd,
        )
        if qty < 0.000001:
            return

        if dry:
            with state.lock:
                state.current_side = signal
                state.entry_price  = price
                state.entry_qty    = qty
                state.entry_time   = datetime.now()
                state.dry_run_stop = stop_price
            tg.trade_opened(symbol, signal, qty, price, stop_price,
                            chat_id=cid, dry_run=True, ai_note=ai_note)
        else:
            order_side = "buy" if signal == "long" else "sell"
            sl_side    = "sell" if signal == "long" else "buy"
            exchange.set_leverage(symbol, user.eff_leverage, api_key=k, api_secret=s)
            exchange.place_market_order(symbol, order_side, qty, api_key=k, api_secret=s)
            exchange.place_stop_order(symbol, sl_side, qty, stop_price, api_key=k, api_secret=s)
            with state.lock:
                state.current_side = signal
                state.entry_price  = price
                state.entry_qty    = qty
                state.entry_time   = datetime.now()
            tg.trade_opened(symbol, signal, qty, price, stop_price,
                            chat_id=cid, ai_note=ai_note)

        log.info(f"[{user.chat_id}:{symbol}]{tag} Opened {signal}  qty={qty:.6f}  "
                 f"entry={price:.2f}  stop={stop_price:.2f}")

    except Exception as e:
        log.error(f"[{user.chat_id}:{symbol}] Cycle error: {e}", exc_info=True)
        tg.error_alert(f"[{symbol}] {e}", chat_id=cid)


def _seconds_to_next_candle(interval_hours: int = 4, buffer_secs: int = 90) -> float:
    now      = datetime.now(timezone.utc)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    elapsed  = (now - midnight).total_seconds()
    candle_s = interval_hours * 3600
    return (int(elapsed / candle_s) + 1) * candle_s - elapsed + buffer_secs


def _run_all_cycles() -> None:
    for user in users_module.db.all_active():
        ustates = _get_user_states(user)
        for sym in list(ustates.keys()):
            if sym in ustates:
                run_cycle(sym, ustates[sym], user)


def _send_cycle_updates(next_check_str: str) -> None:
    for user in users_module.db.all_active():
        ustates = all_user_states.get(user.chat_id, {})
        if not ustates:
            continue
        snap = [
            (sym, st.last_price, st.last_signal, st.current_side, st.last_adx)
            for sym, st in ustates.items()
        ]
        tg.cycle_update(snap, next_check_str, chat_id=user.chat_id, dry_run=user.dry_run)


def _ai_retrainer_loop() -> None:
    """
    Background daemon thread.
    - Drains training requests from AIStrategy (lazy: first time a symbol uses AI)
    - Proactively retrains existing models every AI_RETRAIN_DAYS days
    - Sends a Telegram summary on completion
    """
    try:
        from ai import trainer as ai_trainer
        from ai import news_cache
        import lightgbm  # noqa: F401 — fail early if not installed
    except ImportError as e:
        log.warning(f"[AI] Retrainer disabled: {e}")
        return

    news_cache.init()

    last_retrain: dict[str, datetime] = {}
    INTERVAL_SECS = 3600  # check every hour; actual retrain throttled by AI_RETRAIN_DAYS

    while True:
        time.sleep(INTERVAL_SECS)
        now = datetime.now(timezone.utc)

        # Collect symbols that need training
        need_train: set[str] = set(pop_training_requests())

        # Add symbols whose model is stale (or missing) for users using AI strategy
        for user in users_module.db.all_active():
            for uid, states in all_user_states.items():
                if uid != user.chat_id:
                    continue
                for sym, st in states.items():
                    with st.lock:
                        is_ai = isinstance(st.strategy, AIStrategy)
                    if not is_ai:
                        continue
                    from ai import model_store
                    last = last_retrain.get(sym)
                    stale = last is None or (now - last).days >= config.AI_RETRAIN_DAYS
                    if stale or not model_store.exists(sym):
                        need_train.add(sym)

        if not need_train:
            continue

        log.info(f"[AI] Retrainer: training {sorted(need_train)}")

        for sym in sorted(need_train):
            # Find users who care about this symbol (for notifications)
            notif_chats = [
                u.chat_id
                for u in users_module.db.all_active()
                if sym in u.effective_symbols()
                and any(isinstance(st.strategy, AIStrategy)
                        for st in all_user_states.get(u.chat_id, {}).values()
                        if st.symbol == sym)
            ]

            for cid in notif_chats:
                tg.send(f"🤖 <b>AI retraining {sym}…</b>", chat_id=cid)

            try:
                meta = ai_trainer.train_symbol(sym)
                last_retrain[sym] = now

                top = ", ".join(f"{f}" for f, _ in meta.get("top_features", [])[:3])
                lp  = meta.get("long_precision",  meta.get("win_rate", 0))
                sp  = meta.get("short_precision", meta.get("win_rate", 0))
                msg = (
                    f"🤖 <b>AI model ready — {sym}</b>\n"
                    f"AUC: <b>{meta['auc']:.3f}</b>  (random baseline = 0.500)\n"
                    f"Long precision: <b>{lp:.1%}</b>  "
                    f"Short precision: <b>{sp:.1%}</b>\n"
                    f"Opportunities: {meta['baseline_wr']:.1%} of candles\n"
                    f"Filter rate: {meta['filter_rate']:.1%}  "
                    f"(candles AI says flat)\n"
                    f"Train: {meta['train_n']}  Test: {meta['test_n']}\n"
                    f"Top features: {top}"
                )
                for cid in notif_chats:
                    tg.send(msg, chat_id=cid)

            except Exception as e:
                log.error(f"[AI] Retrain failed for {sym}: {e}", exc_info=True)
                for cid in notif_chats:
                    tg.send(f"⚠️ AI retrain failed for {sym}: {e}", chat_id=cid)


def main():
    # Initialize states for all currently active users
    for user in users_module.db.all_active():
        _get_user_states(user)

    # Startup notification to all admins
    admin_ids = [u.chat_id for u in users_module.db.all_users() if u.is_admin]
    all_syms  = list({s for u in users_module.db.all_active() for s in u.effective_symbols()})
    prices    = {}
    for sym in all_syms:
        try:
            prices[sym] = exchange.get_mark_price(sym)
        except Exception:
            pass
    for cid in admin_ids:
        tg.bot_started(all_syms, TIMEFRAME, prices, chat_id=cid)

    # AI retrainer (starts in background; no-op if lightgbm not installed)
    threading.Thread(target=_ai_retrainer_loop, daemon=True, name="ai-retrainer").start()

    telegram_bot.start(all_user_states)

    # Initial cycle
    _run_all_cycles()
    wait0  = _seconds_to_next_candle()
    next0  = datetime.now(timezone.utc) + timedelta(seconds=wait0)
    _send_cycle_updates(next0.strftime("%H:%M UTC"))

    while True:
        wait   = _seconds_to_next_candle()
        next_t = datetime.now(timezone.utc) + timedelta(seconds=wait)
        log.info(f"Next cycle at {next_t.strftime('%Y-%m-%d %H:%M:%S')} UTC  ({wait/60:.1f} min)")
        time.sleep(wait)

        _run_all_cycles()

        next_wait = _seconds_to_next_candle()
        next_t2   = datetime.now(timezone.utc) + timedelta(seconds=next_wait)
        _send_cycle_updates(next_t2.strftime("%H:%M UTC"))


if __name__ == "__main__":
    main()
