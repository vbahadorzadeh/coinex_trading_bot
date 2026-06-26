"""
Telegram control panel — multi-user, fully graphical.

Navigation model:
  • Button presses EDIT the current message in place (no message spam).
  • Text commands (/status, /help, etc.) send new messages.
  • Callback data format: "action" or "action:arg1:arg2"
  • Public commands work for anyone; trading commands require active sub + keys.
"""

import threading
import time
import logging
from datetime import datetime

import requests

import config
import exchange
import payment
import users as users_module
from users import UserRecord
from state import BotState

log = logging.getLogger(__name__)

_API              = f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}"
_ctx              = threading.local()   # chat_id, user, message_id per-request
_MARKETS_PER_PAGE = 8

# chat_id → message_id of the one persistent "panel" message per user.
# Every _reply() call edits this message instead of sending a new one,
# giving the feel of a single always-up-to-date control panel.
_panel_msg: dict[int, int] = {}


# ── Telegram API primitives ───────────────────────────────────────────────────

def _api_post(method: str, payload: dict) -> dict:
    try:
        r = requests.post(f"{_API}/{method}", json=payload, timeout=(5, 10))
        return r.json()
    except Exception as e:
        log.warning(f"Telegram {method} failed: {e}")
        return {}


def _send_to(chat_id, text: str, keyboard: dict = None) -> int | None:
    """Send a new message. Returns its message_id (used to register as the panel)."""
    if not config.TELEGRAM_TOKEN or not chat_id:
        return None
    payload = {"chat_id": str(chat_id), "text": text, "parse_mode": "HTML"}
    if keyboard:
        payload["reply_markup"] = keyboard
    res = _api_post("sendMessage", payload)
    return (res.get("result") or {}).get("message_id")


def _edit_message(chat_id, message_id, text: str, keyboard: dict = None) -> bool:
    """Edit an existing message. Returns False if Telegram rejects the edit."""
    payload = {
        "chat_id":    str(chat_id),
        "message_id": message_id,
        "text":       text,
        "parse_mode": "HTML",
    }
    if keyboard:
        payload["reply_markup"] = keyboard
    res = _api_post("editMessageText", payload)
    return res.get("ok", False)


def _reply(text: str, keyboard: dict = None) -> None:
    """Edit the persistent panel message for this chat.

    Priority: callback's own message_id > stored panel > send new.
    Keeps the last PM as the single living control panel — no message pile-up.
    """
    cid = getattr(_ctx, "chat_id", None)
    if not cid:
        return
    # For button presses _ctx.message_id is already the right message to edit.
    # For text commands it's None, so we fall back to the stored panel message.
    mid = getattr(_ctx, "message_id", None) or _panel_msg.get(cid)
    if mid:
        ok = _edit_message(cid, mid, text, keyboard)
        if ok:
            _panel_msg[cid] = mid
            return
    # Edit failed (message deleted, 48-h limit) or no panel yet — send fresh.
    new_mid = _send_to(cid, text, keyboard)
    if new_mid:
        _panel_msg[cid] = new_mid


def _send(text: str, keyboard: dict = None) -> None:
    """Always send a brand-new message (background trade/cycle notifications)."""
    cid = getattr(_ctx, "chat_id", None) or config.TELEGRAM_CHAT_ID
    _send_to(cid, text, keyboard)


def _answer_callback(cb_id: str) -> None:
    try:
        requests.post(f"{_API}/answerCallbackQuery",
                      json={"callback_query_id": cb_id}, timeout=(3, 5))
    except Exception:
        pass


def _get_updates(offset: int) -> list:
    try:
        r = requests.get(f"{_API}/getUpdates",
                         params={"offset": offset, "timeout": 20,
                                 "allowed_updates": ["message", "callback_query"]},
                         timeout=(5, 25))
        return r.json().get("result", [])
    except Exception:
        return []


def _register_commands() -> None:
    cmds = [
        {"command": "start",         "description": "Register / open control panel"},
        {"command": "menu",          "description": "Main control panel"},
        {"command": "status",        "description": "Live status: /status or /status BTC"},
        {"command": "balance",       "description": "Futures balance"},
        {"command": "myaccount",     "description": "Subscription & key status"},
        {"command": "pay",           "description": "Payment instructions ($10 USDT/month)"},
        {"command": "verifypayment", "description": "/verifypayment <tx_hash>"},
        {"command": "setkeys",       "description": "/setkeys <api_key> <api_secret>"},
        {"command": "help",          "description": "All commands"},
    ]
    try:
        requests.post(f"{_API}/setMyCommands", json={"commands": cmds}, timeout=10)
    except Exception:
        pass


# ── Keyboard helpers ──────────────────────────────────────────────────────────

def _btn(label: str, data: str) -> dict:
    return {"text": label, "callback_data": data}


def _kb(*rows) -> dict:
    return {"inline_keyboard": list(rows)}


def _chunk(lst: list, n: int) -> list[list]:
    return [lst[i:i+n] for i in range(0, len(lst), n)]


# ── User / state helpers ──────────────────────────────────────────────────────

def _user() -> UserRecord | None:
    return getattr(_ctx, "user", None)


def _resolve(arg: str, states: dict) -> str | None:
    arg = arg.upper()
    if arg in states:
        return arg
    matches = [s for s in states if s.startswith(arg) or arg in s]
    return matches[0] if len(matches) == 1 else None


def _targets(args: list, states: dict) -> list[str]:
    if not args or args[0].lower() == "all":
        return list(states.keys())
    sym = _resolve(args[0], states)
    return [sym] if sym else []


def _ensure_user_states(user: UserRecord, all_user_states: dict) -> dict[str, BotState]:
    if user.chat_id not in all_user_states:
        all_user_states[user.chat_id] = {s: BotState(s) for s in user.effective_symbols()}
    return all_user_states[user.chat_id]


def _fmt_price(p: float) -> str:
    if p >= 1000:  return f"${p:,.2f}"
    if p >= 1:     return f"${p:,.4f}"
    return f"${p:.6f}"


# ══════════════════════════════════════════════════════════════════════════════
# Screen builders — each returns (text, keyboard)
# ══════════════════════════════════════════════════════════════════════════════

def _screen_menu(u: UserRecord, states: dict):
    mode  = "📄 PAPER" if u.dry_run else "⚡ Live"
    syms  = u.effective_symbols()
    lines = [f"<b>🤖 Trading Bot</b>  {mode}", f"Symbols: {', '.join(s.replace('USDT','') for s in syms)}", ""]

    # Compact positions
    any_pos = False
    for sym, st in states.items():
        with st.lock:
            side = st.current_side
            price = st.last_price
        if side != "flat":
            any_pos = True
            lines.append(f"  ● {sym.replace('USDT','')}  {side.upper()}  {_fmt_price(price)}")
    if not any_pos:
        lines.append("  All positions: FLAT")

    kb = _kb(
        [_btn("📊 Status",     "status"),      _btn("💰 Balance",    "balance")],
        [_btn("📌 Positions",  "position"),    _btn("❌ Close All",  "close_confirm:all")],
        [_btn("⏸ Pause All",  "pause:all"),   _btn("▶️ Resume All", "resume:all")],
        [_btn("⚙️ Settings",  "settings"),    _btn("📈 Backtest",   "backtest:all")],
        [_btn("📋 Pairs",      "pairs_menu"),  _btn("📊 Markets",   "markets:0")],
        [_btn("📈 Strategy",   "strategy_menu"), _btn("📄 Paper",   "dryrun_menu")],
        [_btn("👤 My Account", "myaccount"),   _btn("❓ Help",       "help")],
    )
    return "\n".join(lines), kb


def _screen_settings(u: UserRecord):
    def _v(attr, cfg_val, fmt):
        val = getattr(u, attr, None)
        return (f"{fmt(val)} ✏️" if val is not None else fmt(cfg_val))

    lev  = _v("leverage",         config.LEVERAGE,         lambda v: f"{v}x")
    adx  = _v("adx_min",          config.ADX_TREND_MIN,    lambda v: f"{v}")
    atr  = _v("atr_stop_mult",    config.ATR_STOP_MULT,    lambda v: f"{v}×ATR")
    risk = _v("risk_per_trade",    config.RISK_PER_TRADE,   lambda v: f"{v*100:.2f}%")
    minp = _v("min_position_usd",  config.MIN_POSITION_USD, lambda v: f"${v}")
    maxp = _v("max_position_usd",  config.MAX_POSITION_USD, lambda v: f"${v}")
    mode = "📄 Paper" if u.dry_run else "⚡ Live"

    text = (
        "<b>⚙️ Your Settings</b>  <i>(✏️ = override)</i>\n\n"
        f"🔧 Leverage    {lev}\n"
        f"📊 ADX Min     {adx}\n"
        f"🛑 ATR Stop    {atr}\n"
        f"💰 Risk        {risk}\n"
        f"📉 Min Pos     {minp}\n"
        f"📈 Max Pos     {maxp}\n"
        f"📄 Mode        {mode}"
    )
    kb = _kb(
        [_btn(f"🔧 Leverage ({lev})",    "set_pick:leverage"),
         _btn(f"📊 ADX ({adx})",         "set_pick:adx")],
        [_btn(f"🛑 ATR Stop ({atr})",    "set_pick:atr_stop"),
         _btn(f"💰 Risk ({risk})",        "set_pick:risk")],
        [_btn(f"📉 Min Pos ({minp})",    "set_pick:min_pos"),
         _btn(f"📈 Max Pos ({maxp})",    "set_pick:max_pos")],
        [_btn("📄 Paper Trading",         "dryrun_menu")],
        [_btn("🤖 AI Models",             "ai_menu")],
        [_btn("↩️ Reset All to Defaults", "settings_reset_all")],
        [_btn("← Menu",                   "menu")],
    )
    return text, kb


def _screen_ai_menu(u: UserRecord, states: dict):
    from ai import model_store
    lines = ["<b>🤖 AI Signal Generator</b>\n",
             f"Confidence threshold: <b>{config.AI_CONFIDENCE_MIN:.0%}</b>\n"]

    for sym in u.effective_symbols():
        coin  = sym.replace("USDT", "")
        st    = states.get(sym)
        is_ai = st and "ai" in getattr(st, "strategy_name", "")

        meta = model_store.get_metadata(sym)
        if not meta:
            status = "⬜ no model"
        elif "error" in meta:
            status = f"❌ {meta['error'][:40]}"
        else:
            dt   = meta.get("trained_at", "")[:10]
            auc  = meta.get("auc", 0)
            prec = meta.get("win_rate", 0)
            status = f"✅ AUC {auc:.3f}  Prec {prec:.1%}  ({dt})"

        mode = " [AI ON]" if is_ai else ""
        lines.append(f"  {coin:<6}{mode}  {status}")

    lines.append("\n<i>AI independently generates LONG/SHORT/FLAT signals.\n"
                 "Each trade notification includes AI reasoning.\n"
                 f"Models retrain every {config.AI_RETRAIN_DAYS} days automatically.</i>")

    sym_btns = [_btn(f"📊 {s.replace('USDT','')}", f"ai_detail:{s}")
                for s in u.effective_symbols()]
    rows = _chunk(sym_btns, 3)
    rows.append([_btn("🔄 Retrain All Now", "ai_retrain:all")])
    rows.append([_btn("← Settings",         "settings")])
    return "\n".join(lines), _kb(*rows)


def _screen_ai_detail(sym: str):
    from ai import model_store
    meta = model_store.get_metadata(sym)
    if not meta:
        return (
            f"<b>🤖 AI — {sym}</b>\n\nNo model trained yet.\n"
            "Switch to AI strategy to trigger automatic training,\n"
            "or press Retrain Now.",
            _kb([_btn("🔄 Retrain Now", f"ai_retrain:{sym}"),
                 _btn("← AI Models",   "ai_menu")])
        )
    if "error" in meta:
        return (
            f"<b>🤖 AI — {sym}</b>\n\n❌ Last train failed:\n{meta['error']}",
            _kb([_btn("🔄 Retrain Now", f"ai_retrain:{sym}"),
                 _btn("← AI Models",   "ai_menu")])
        )

    top = "\n".join(f"  {i+1}. {f}" for i, (f, _) in enumerate(meta.get("top_features", [])[:5]))
    lp   = meta.get("long_precision",  meta.get("win_rate", 0))
    sp   = meta.get("short_precision", meta.get("win_rate", 0))
    bwr  = meta.get("baseline_wr", 0)
    text = (
        f"<b>🤖 AI Model — {sym}</b>\n\n"
        f"Trained:      {meta.get('trained_at','')[:16]} UTC\n"
        f"Candles:      {meta.get('candles', '?')}\n"
        f"Train / Test: {meta.get('train_n','?')} / {meta.get('test_n','?')}\n\n"
        f"<b>Signal quality (test set)</b>\n"
        f"Macro AUC:    <b>{meta.get('auc', 0):.4f}</b>  (random = 0.500)\n"
        f"Long prec:    <b>{lp:.1%}</b>   Short prec: <b>{sp:.1%}</b>\n"
        f"Opportunities:{bwr:.1%} of candles  |  Filter: {meta.get('filter_rate',0):.1%}\n\n"
        f"<b>Top features</b>\n{top or '  —'}\n\n"
        f"<i>Precision = of AI's non-flat signals, % that were correct direction.\n"
        f"Baseline = % of candles with a clear market direction.</i>"
    )
    return text, _kb(
        [_btn("🔄 Retrain Now", f"ai_retrain:{sym}")],
        [_btn("← AI Models",   "ai_menu")],
    )


# ── Per-setting picker config ─────────────────────────────────────────────────

_PARAM_META = {
    "leverage": {
        "label": "🔧 Leverage",
        "hint":  "Higher = bigger profits and losses.",
        "attr":  "leverage",
        "cfg":   lambda: config.LEVERAGE,
        "presets": [1, 2, 3, 5, 7, 10, 15, 20, 50, 100],
        "fmt":   lambda v: f"{int(v)}x",
        "conv":  lambda s: int(float(s)),
        "bounds": (1, 200),
    },
    "adx": {
        "label": "📊 ADX Trend Filter",
        "hint":  "Only open trades when ADX is above this. Higher = stronger trend required.",
        "attr":  "adx_min",
        "cfg":   lambda: config.ADX_TREND_MIN,
        "presets": [10, 12, 15, 17, 19, 20, 22, 25, 28, 30, 35, 40],
        "fmt":   lambda v: str(v),
        "conv":  float,
        "bounds": (0, 100),
    },
    "atr_stop": {
        "label": "🛑 ATR Stop Multiplier",
        "hint":  "Stop = entry ± (multiplier × ATR). Larger = wider stop.",
        "attr":  "atr_stop_mult",
        "cfg":   lambda: config.ATR_STOP_MULT,
        "presets": [1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0],
        "fmt":   lambda v: f"{v}×",
        "conv":  float,
        "bounds": (0.1, 20),
    },
    "risk": {
        "label": "💰 Risk per Trade",
        "hint":  "% of balance risked per trade (based on stop distance).",
        "attr":  "risk_per_trade",
        "cfg":   lambda: config.RISK_PER_TRADE,
        "presets": [0.005, 0.01, 0.015, 0.02, 0.025, 0.03, 0.04, 0.05],
        "fmt":   lambda v: f"{v*100:.2g}%",
        "conv":  lambda s: float(s) / 100,
        "bounds": (0.00001, 0.10),
    },
    "min_pos": {
        "label": "📉 Min Position (USD)",
        "hint":  "Smallest trade notional allowed.",
        "attr":  "min_position_usd",
        "cfg":   lambda: config.MIN_POSITION_USD,
        "presets": [5, 10, 20, 50, 100, 200],
        "fmt":   lambda v: f"${v}",
        "conv":  float,
        "bounds": (1, 10_000),
    },
    "max_pos": {
        "label": "📈 Max Position (USD)",
        "hint":  "Largest trade notional allowed.",
        "attr":  "max_position_usd",
        "cfg":   lambda: config.MAX_POSITION_USD,
        "presets": [100, 200, 500, 1000, 2000, 5000],
        "fmt":   lambda v: f"${v}",
        "conv":  float,
        "bounds": (1, 100_000),
    },
}


def _screen_set_pick(u: UserRecord, param: str, saved_msg: str = ""):
    meta = _PARAM_META.get(param)
    if not meta:
        return "❌ Unknown parameter.", _kb([_btn("← Settings", "settings")])

    attr      = meta["attr"]
    cur_val   = getattr(u, attr, None)
    cfg_val   = meta["cfg"]()
    eff_val   = cur_val if cur_val is not None else cfg_val
    fmt       = meta["fmt"]
    presets   = meta["presets"]

    status_line = ""
    if saved_msg:
        status_line = f"\n{saved_msg}"
    override = f"  <i>(global default: {fmt(cfg_val)})</i>" if cur_val is not None else ""

    text = (
        f"<b>{meta['label']}</b>\n"
        f"Current: <b>{fmt(eff_val)}</b>{override}{status_line}\n\n"
        f"<i>{meta['hint']}</i>"
    )

    # Preset buttons — mark active value with ✅
    preset_btns = []
    for v in presets:
        label = fmt(v) + (" ✅" if abs(v - eff_val) < 1e-9 else "")
        preset_btns.append(_btn(label, f"set_val:{param}:{v}"))

    rows = _chunk(preset_btns, 4)
    rows.append([
        _btn("✏️ Custom value", f"set_custom:{param}"),
        _btn("↩️ Default",     f"set_reset:{param}"),
    ])
    rows.append([_btn("← Settings", "settings")])

    return text, _kb(*rows)


def _screen_strategy(u: UserRecord, states: dict):
    from strategies import REGISTRY

    lines = ["<b>📈 Strategy</b>\n"]
    for sym, st in states.items():
        coin = sym.replace("USDT", "")
        with st.lock:
            name = st.strategy_name
        lines.append(f"  {coin:<6}  {name}")

    text = "\n".join(lines)

    # "Set all" buttons
    all_btns = [_btn(f"All → {n}", f"strategy_all:{n}") for n in REGISTRY]
    rows = [all_btns]

    # Per-symbol buttons
    sym_btns = [_btn(sym.replace("USDT", ""), f"strategy_sym:{sym}") for sym in states]
    rows += _chunk(sym_btns, 4)
    rows.append([_btn("← Menu", "menu")])

    return text, _kb(*rows)


def _screen_strategy_sym(u: UserRecord, states: dict, sym: str):
    from strategies import REGISTRY

    st   = states.get(sym)
    cur  = st.strategy_name if st else config.STRATEGY
    coin = sym.replace("USDT", "")

    text = f"<b>📈 Strategy for {coin}</b>\n\nCurrent: <b>{cur}</b>"

    btns = []
    for name, cls in REGISTRY.items():
        label = f"✅ {name}" if name == cur else name
        btns.append(_btn(label, f"strategy_set:{sym}:{name}"))

    return text, _kb(*[[b] for b in btns], [_btn("← Strategy", "strategy_menu")])


def _screen_dryrun(u: UserRecord, states: dict):
    mode = "📄 PAPER" if u.dry_run else "⚡ LIVE"
    lines = [
        f"<b>📄 Paper Trading</b>\n",
        f"Mode:    <b>{mode}</b>",
        f"Balance: ${config.DRY_RUN_BALANCE:,.2f} per symbol\n",
    ]
    if u.dry_run:
        for sym, st in states.items():
            coin = sym.replace("USDT", "")
            with st.lock:
                bal  = st.dry_run_balance
                side = st.current_side
            ret = (bal / config.DRY_RUN_BALANCE - 1) * 100 if config.DRY_RUN_BALANCE else 0
            pos = f"  [{side.upper()}]" if side != "flat" else ""
            lines.append(f"  {coin:<6} ${bal:,.2f} ({ret:+.1f}%){pos}")

    if u.dry_run:
        toggle = [_btn("⚡ Switch to Live Trading", "dryrun:off")]
    else:
        toggle = [_btn("📄 Enable Paper Trading",   "dryrun:on")]

    kb = _kb(
        toggle,
        [_btn("💰 Set Balance", "dryrun:set_balance"),
         _btn("🔄 Reset All",  "dryrun:reset")],
        [_btn("← Settings",    "settings")],
    )
    return "\n".join(lines), kb


def _screen_pairs(u: UserRecord, states: dict):
    syms  = u.effective_symbols()
    lines = [f"<b>📋 Active Pairs ({len(syms)})</b>\n"]
    for sym in syms:
        st    = states.get(sym)
        coin  = sym.replace("USDT", "")
        if st:
            with st.lock:
                side  = st.current_side
                price = st.last_price
            pos    = f"  [{side.upper()}]" if side != "flat" else ""
            price_s = f"  {_fmt_price(price)}" if price else ""
            lines.append(f"  {coin}{pos}{price_s}")
        else:
            lines.append(f"  {coin}")

    remove_btns = [_btn(f"❌ {s.replace('USDT','')}", f"pairs_remove:{s}") for s in syms]
    rows = _chunk(remove_btns, 3)
    rows.append([_btn("➕ Add from Markets", "markets:0")])
    rows.append([_btn("← Menu", "menu")])

    return "\n".join(lines), _kb(*rows)


def _screen_markets(u: UserRecord, page: int = 0):
    try:
        tickers = exchange.get_tickers()
    except Exception as e:
        return f"❌ Failed to fetch markets: {e}", _kb([_btn("← Menu", "menu")])

    tickers    = [t for t in tickers if t["market"].endswith("USDT")]
    total      = len(tickers)
    pages      = max(1, (total + _MARKETS_PER_PAGE - 1) // _MARKETS_PER_PAGE)
    page       = max(0, min(page, pages - 1))
    slice_     = tickers[page * _MARKETS_PER_PAGE:(page + 1) * _MARKETS_PER_PAGE]
    user_syms  = set(u.effective_symbols())

    def _vol(v):
        if v >= 1e9: return f"{v/1e9:.1f}B"
        if v >= 1e6: return f"{v/1e6:.0f}M"
        if v >= 1e3: return f"{v/1e3:.0f}K"
        return f"{v:.0f}"

    def _px(p):
        if p >= 1000: return f"{p:,.0f}"
        if p >= 1:    return f"{p:.3f}"
        return f"{p:.5f}"

    lines = [f"<b>📊 CoinEx Futures</b>  Page {page+1}/{pages}\n<code>"]
    lines.append(f"{'':>3}  {'Symbol':<12} {'Price':>10} {'Vol':>7}  {'Chg':>6}")
    lines.append("─" * 44)
    for i, t in enumerate(slice_, page * _MARKETS_PER_PAGE + 1):
        mark = "●" if t["market"] in user_syms else " "
        lines.append(
            f"{i:>3}{mark} {t['market']:<12} {_px(t['last']):>10} "
            f"${_vol(t['value']):>6}  {t['change']:+.1f}%"
        )
    lines.append("</code>")
    lines.append("<i>● = already trading</i>")

    # Add buttons for markets not already in user's pairs
    add_btns = [
        _btn(f"➕ {t['market'].replace('USDT','')}", f"mkt_add:{t['market']}")
        for t in slice_ if t["market"] not in user_syms
    ]
    rows = _chunk(add_btns, 4) if add_btns else []

    nav = []
    if page > 0:
        nav.append(_btn("← Prev", f"markets:{page-1}"))
    nav.append(_btn(f"{page+1}/{pages}", "markets_noop"))
    if page < pages - 1:
        nav.append(_btn("Next →", f"markets:{page+1}"))
    rows.append(nav)
    rows.append([_btn("← Pairs", "pairs_menu")])

    return "\n".join(lines), _kb(*rows)


def _screen_status(u: UserRecord, states: dict):
    mode  = "📄 PAPER" if u.dry_run else ""
    lines = [f"<b>🤖 Status</b>{('  ' + mode) if mode else ''}\n"]

    for sym, st in states.items():
        coin = sym.replace("USDT", "")
        with st.lock:
            side   = st.current_side
            price  = st.last_price
            adx    = st.last_adx
            signal = st.last_signal
            paused = st.paused
            halted = st.halted

        regime = "✅" if adx >= u.eff_adx_min else "⛔"
        dot    = "●" if side != "flat" else "○"
        ctrl   = "🛑" if halted else ("⏸" if paused else "")
        tag    = f"[{side.upper()}]" if side != "flat" else ""
        lines.append(
            f"  {dot} {coin:<5} {_fmt_price(price):>12}  "
            f"{signal.upper():<5} {tag:<7} {regime}{adx:.0f} {ctrl}"
        )

    sym_btns = [_btn(s.replace("USDT",""), f"status_sym:{s}") for s in states]
    rows  = _chunk(sym_btns, 4)
    rows += [[_btn("🔄 Refresh", "status"), _btn("← Menu", "menu")]]
    return "\n".join(lines), _kb(*rows)


def _screen_status_sym(u: UserRecord, states: dict, sym: str):
    st = states.get(sym)
    if not st:
        return f"❌ {sym} not found.", _kb([_btn("← Status", "status")])

    with st.lock:
        side    = st.current_side
        entry   = st.entry_price
        qty     = st.entry_qty
        price   = st.last_price
        balance = st.last_balance
        adx     = st.last_adx
        signal  = st.last_signal
        paused  = st.paused
        halted  = st.halted
        peak    = st.peak_balance
        pnl     = st.session_pnl
        trades  = st.session_trades
        ts      = st.last_cycle_time

    lev    = u.eff_leverage
    dd     = (peak - balance) / peak * 100 if peak > 0 else 0
    regime = f"✅ TREND (ADX {adx:.1f})" if adx >= u.eff_adx_min else f"⛔ CHOPPY (ADX {adx:.1f})"
    ctrl   = "🛑 HALTED" if halted else ("⏸ PAUSED" if paused else "▶️ RUNNING")
    ts_s   = ts.strftime("%H:%M:%S") if ts else "—"
    mode   = "  📄 PAPER" if u.dry_run else ""

    pos_block = ""
    if side != "flat" and price and entry:
        unreal    = ((price - entry) * qty if side == "long"
                     else (entry - price) * qty) * lev
        pos_block = (
            f"\n\n<b>📌 Position</b>\n"
            f"Side:   {side.upper()}\n"
            f"Entry:  {_fmt_price(entry)}\n"
            f"Qty:    {qty:.6f}\n"
            f"Unreal: ${unreal:+.2f}"
        )
    else:
        pos_block = "\n\n<b>📌 Position</b>  FLAT"

    text = (
        f"<b>📊 {sym}</b>  {ctrl}{mode}\n"
        f"Last cycle: {ts_s}\n\n"
        f"<b>💰 Balance</b>\n"
        f"${balance:,.2f}  |  Peak ${peak:,.2f}  (-{dd:.1f}%)\n"
        f"{trades}t  PnL ${pnl:+.2f}\n\n"
        f"<b>📈 Market</b>\n"
        f"Price:  {_fmt_price(price)}  •  Signal: {signal.upper()}\n"
        f"Regime: {regime}"
        f"{pos_block}"
    )

    if halted:
        ctrl_row = [_btn("▶️ Resume & Unhalt", f"resume:{sym}")]
    elif paused:
        ctrl_row = [_btn("▶️ Resume",           f"resume:{sym}"),
                    _btn("❌ Close",             f"close_confirm:{sym}")]
    else:
        ctrl_row = [_btn("⏸ Pause",             f"pause:{sym}"),
                    _btn("❌ Close",             f"close_confirm:{sym}")]

    kb = _kb(
        ctrl_row,
        [_btn("🔄 Refresh", f"status_sym:{sym}"), _btn("← All Status", "status")],
    )
    return text, kb


# ══════════════════════════════════════════════════════════════════════════════
# Callback handlers
# ══════════════════════════════════════════════════════════════════════════════

def _cb_menu(args, states):
    _reply(*_screen_menu(_user(), states))


def _cb_status(args, states):
    _reply(*_screen_status(_user(), states))


def _cb_status_sym(args, states):
    if not args:
        return _cb_status([], states)
    sym = args[0]
    _reply(*_screen_status_sym(_user(), states, sym))


def _cb_balance(args, states):
    u = _user()
    try:
        bal = exchange.get_account_balance("USDT", api_key=u.api_key, api_secret=u.api_secret)
        for st in states.values():
            with st.lock:
                st.last_balance = bal
        _reply(f"💰 <b>Balance: ${bal:,.4f} USDT</b>",
               _kb([_btn("← Menu", "menu")]))
    except Exception as e:
        _reply(f"❌ {e}", _kb([_btn("← Menu", "menu")]))


def _cb_position(args, states):
    u    = _user()
    syms = list(states.keys()) if not args or args[0] == "all" else [args[0]]
    lines = []
    for sym in syms:
        try:
            pos = exchange.get_position(sym, api_key=u.api_key, api_secret=u.api_secret)
            if not pos:
                lines.append(f"<b>{sym}</b>  FLAT")
            else:
                side   = pos.get("side", "?")
                qty    = float(pos.get("amount", 0))
                entry  = float(pos.get("avg_entry_price", 0))
                unreal = float(pos.get("unrealized_pnl", 0))
                lines.append(f"<b>{sym}</b>  {side.upper()}\n"
                              f"  Qty {qty:.6f}  Entry {_fmt_price(entry)}\n"
                              f"  Unreal ${unreal:+.4f}")
        except Exception as e:
            lines.append(f"<b>{sym}</b>  error: {e}")
    text = "\n\n".join(lines) if lines else "No positions"
    _reply(text, _kb([_btn("🔄 Refresh", "position"), _btn("← Menu", "menu")]))


def _cb_settings(args, states):
    _reply(*_screen_settings(_user()))


def _cb_ai_menu(args, states):
    _reply(*_screen_ai_menu(_user(), states))


def _cb_ai_detail(args, states):
    if not args:
        return _cb_ai_menu([], states)
    _reply(*_screen_ai_detail(args[0]))


def _cb_ai_retrain(args, states):
    u      = _user()
    target = args[0] if args else "all"
    syms   = u.effective_symbols() if target == "all" else [target]

    _reply(
        f"⏳ <b>AI retraining {len(syms)} symbol(s)…</b>\n"
        "You'll get a message when each model is ready.\n\n"
        "<i>Training runs in the background.</i>",
        _kb([_btn("← AI Models", "ai_menu")])
    )

    def _do_retrain():
        from ai import trainer as ai_trainer
        for sym in syms:
            try:
                meta = ai_trainer.train_symbol(sym)
                top  = ", ".join(f for f, _ in meta.get("top_features", [])[:3])
                tg._send_to(u.chat_id,
                    f"🤖 <b>Retrain complete — {sym}</b>\n"
                    f"AUC <b>{meta['auc']:.3f}</b>  WR {meta['win_rate']:.1%}  "
                    f"Filter {meta['filter_rate']:.1%}\n"
                    f"Top: {top}"
                )
            except Exception as e:
                tg._send_to(u.chat_id, f"❌ Retrain failed {sym}: {e}")

    threading.Thread(target=_do_retrain, daemon=True, name="tg-ai-retrain").start()


def _cb_settings_reset_all(args, states):
    u = _user()
    for attr in ("leverage", "adx_min", "atr_stop_mult", "risk_per_trade",
                 "min_position_usd", "max_position_usd"):
        setattr(u, attr, None)
    users_module.db.update(u)
    _reply(*_screen_settings(u))


def _cb_set_pick(args, states):
    if not args:
        return _cb_settings([], states)
    _reply(*_screen_set_pick(_user(), args[0]))


def _cb_set_val(args, states):
    if len(args) < 2:
        return _cb_settings([], states)
    param, raw = args[0], args[1]
    meta = _PARAM_META.get(param)
    if not meta:
        return _cb_settings([], states)

    u = _user()
    try:
        val = meta["conv"](raw)
        lo, hi = meta["bounds"]
        if not (lo <= val <= hi):
            _reply(*_screen_set_pick(u, param, f"⚠️ Value out of range ({lo}–{hi})"))
            return
        setattr(u, meta["attr"], val)
        users_module.db.update(u)
        _reply(*_screen_set_pick(u, param, f"✅ Saved: {meta['fmt'](val)}"))
    except Exception as e:
        _reply(*_screen_set_pick(u, param, f"❌ Error: {e}"))


def _cb_set_reset(args, states):
    if not args:
        return _cb_settings([], states)
    param = args[0]
    meta  = _PARAM_META.get(param)
    if not meta:
        return _cb_settings([], states)
    u = _user()
    setattr(u, meta["attr"], None)
    users_module.db.update(u)
    _reply(*_screen_set_pick(u, param, f"↩️ Reset to global default ({meta['fmt'](meta['cfg']())})"))


def _cb_set_custom(args, states):
    if not args:
        return _cb_settings([], states)
    param = args[0]
    meta  = _PARAM_META.get(param)
    if not meta:
        return _cb_settings([], states)

    lo, hi = meta["bounds"]
    text = (
        f"<b>{meta['label']} — Custom Value</b>\n\n"
        f"Current: {meta['fmt'](getattr(_user(), meta['attr'], None) or meta['cfg']())}\n"
        f"Range: {lo} – {hi}\n\n"
        f"Type the command:\n"
        f"<code>/set {param.replace('_stop','stop').replace('_pos','').replace('min','min').replace('max','max')} &lt;value&gt;</code>\n\n"
        f"<i>Examples for this setting:\n"
        + "\n".join(f"  /set {param} {meta['fmt'](v)}" for v in meta["presets"][:3])
        + "</i>"
    )
    _reply(text, _kb(
        [_btn(f"← Back to {meta['label']}", f"set_pick:{param}")],
    ))


def _cb_strategy_menu(args, states):
    _reply(*_screen_strategy(_user(), states))


def _cb_strategy_sym(args, states):
    if not args:
        return _cb_strategy_menu([], states)
    sym = args[0]
    if sym not in states:
        return _cb_strategy_menu([], states)
    _reply(*_screen_strategy_sym(_user(), states, sym))


def _cb_strategy_all(args, states):
    from strategies import REGISTRY, get_strategy, resolve_name
    if not args:
        return _cb_strategy_menu([], states)
    name = resolve_name(args[0]) or args[0]
    if name not in REGISTRY:
        return _cb_strategy_menu([], states)
    strat = get_strategy(name)
    for st in states.values():
        with st.lock:
            st.strategy_name = name
            st.strategy      = strat
    _reply(*_screen_strategy(_user(), states))


def _cb_strategy_set(args, states):
    from strategies import REGISTRY, get_strategy, resolve_name
    if len(args) < 2:
        return _cb_strategy_menu([], states)
    sym, raw_name = args[0], args[1]
    name = resolve_name(raw_name) or raw_name
    if name not in REGISTRY or sym not in states:
        return _cb_strategy_menu([], states)
    strat = get_strategy(name)
    with states[sym].lock:
        states[sym].strategy_name = name
        states[sym].strategy      = strat
    _reply(*_screen_strategy(_user(), states))


def _cb_dryrun_menu(args, states):
    _reply(*_screen_dryrun(_user(), states))


def _cb_dryrun(args, states):
    u   = _user()
    sub = args[0] if args else ""

    if sub == "on":
        if not u.dry_run:
            u.dry_run = True
            users_module.db.update(u)
            for st in states.values():
                with st.lock:
                    st.current_side   = "flat"
                    st.entry_price    = st.entry_qty = 0.0
                    st.entry_time     = None
                    st.dry_run_stop   = 0.0
                    st.session_pnl    = 0.0
                    st.session_trades = 0
                    st.peak_balance   = st.dry_run_balance

    elif sub == "off":
        if u.dry_run:
            u.dry_run = False
            users_module.db.update(u)
            for st in states.values():
                with st.lock:
                    st.current_side   = "flat"
                    st.entry_price    = st.entry_qty = 0.0
                    st.entry_time     = None
                    st.dry_run_stop   = 0.0
                    st.session_pnl    = 0.0
                    st.session_trades = 0
                    st.peak_balance   = 0.0

    elif sub == "reset":
        for st in states.values():
            with st.lock:
                st.dry_run_balance = config.DRY_RUN_BALANCE
                st.dry_run_stop    = 0.0
                st.current_side    = "flat"
                st.entry_price     = st.entry_qty = 0.0
                st.entry_time      = None
                st.session_pnl     = 0.0
                st.session_trades  = 0
                st.peak_balance    = config.DRY_RUN_BALANCE

    elif sub == "set_balance":
        _reply(
            "💰 <b>Set Paper Balance</b>\n\n"
            f"Current: ${config.DRY_RUN_BALANCE:,.2f}\n\n"
            "Type: <code>/dryrun balance &lt;amount&gt;</code>\n"
            "Example: <code>/dryrun balance 5000</code>",
            _kb([_btn("← Paper Trading", "dryrun_menu")]),
        )
        return

    _reply(*_screen_dryrun(users_module.db.get(_user().chat_id), states))


def _cb_pairs_menu(args, states):
    _reply(*_screen_pairs(_user(), states))


def _cb_pairs_remove(args, states):
    if not args:
        return _cb_pairs_menu([], states)
    sym  = args[0]
    u    = _user()
    syms = u.effective_symbols()
    if sym not in syms:
        return _cb_pairs_menu([], states)
    if len(syms) <= 1:
        text, kb = _screen_pairs(u, states)
        _reply("❌ Cannot remove the last pair.\n\n" + text, kb)
        return
    banner = ""
    st = states.get(sym)
    if st:
        with st.lock:
            side = st.current_side
        if side != "flat":
            banner = f"⚠️ {sym} had an open {side.upper()} — it is now unmanaged!\n\n"
    u.symbols = [s for s in syms if s != sym]
    users_module.db.update(u)
    states.pop(sym, None)
    text, kb = _screen_pairs(u, states)
    _reply(banner + text, kb)


def _cb_markets(args, states):
    page = int(args[0]) if args and args[0].isdigit() else 0
    _reply(*_screen_markets(_user(), page))


def _cb_mkt_add(args, states):
    if not args:
        return _cb_markets(["0"], states)
    sym = args[0]
    u   = _user()
    if sym in u.effective_symbols():
        return _cb_pairs_menu([], states)
    try:
        price = exchange.get_mark_price(sym)
    except Exception as e:
        _reply(f"❌ Cannot add {sym} — {e}", _kb([_btn("← Markets", "markets:0")]))
        return
    u.symbols = u.effective_symbols() + [sym]
    users_module.db.update(u)
    states[sym] = BotState(sym)
    text, kb = _screen_pairs(u, states)
    _reply(f"✅ Added <b>{sym}</b>  ({_fmt_price(price)})\n\n" + text, kb)


def _cb_close_confirm(args, states):
    target = args[0] if args else "all"
    u      = _user()

    if target == "all":
        open_syms = [(s, st) for s, st in states.items() if st.current_side != "flat"]
        if not open_syms:
            _reply("No open positions to close.", _kb([_btn("← Menu", "menu")]))
            return
        lines = ["<b>⚠️ Close ALL positions?</b>\n"]
        for sym, st in open_syms:
            with st.lock:
                side  = st.current_side
                entry = st.entry_price
                price = st.last_price
                qty   = st.entry_qty
            lev = u.eff_leverage
            pnl = ((price - entry) * qty if side == "long"
                   else (entry - price) * qty) * lev
            lines.append(f"  {sym.replace('USDT','')}  {side.upper()}  PnL ≈ ${pnl:+.2f}")
        text = "\n".join(lines)
        kb   = _kb(
            [_btn("✅ Close All", "close_exec:all"), _btn("✗ Cancel", "menu")],
        )
    else:
        st = states.get(target)
        if not st or st.current_side == "flat":
            _reply(f"No open position for {target}.", _kb([_btn("← Status", "status")]))
            return
        with st.lock:
            side  = st.current_side
            entry = st.entry_price
            price = st.last_price
            qty   = st.entry_qty
        lev = u.eff_leverage
        pnl = ((price - entry) * qty if side == "long"
               else (entry - price) * qty) * lev
        text = (
            f"<b>⚠️ Close {target}?</b>\n\n"
            f"Side:  {side.upper()}\n"
            f"Entry: {_fmt_price(entry)}\n"
            f"Price: {_fmt_price(price)}\n"
            f"PnL ≈: ${pnl:+.2f}\n\n"
            "This will place a <b>market close order</b>."
        )
        kb = _kb(
            [_btn("✅ Confirm Close", f"close_exec:{target}"),
             _btn("✗ Cancel",        f"status_sym:{target}")],
        )

    _reply(text, kb)


def _cb_close_exec(args, states):
    u      = _user()
    target = args[0] if args else "all"
    syms   = list(states.keys()) if target == "all" else [target]
    lines  = []
    for sym in syms:
        st = states.get(sym)
        if not st:
            continue
        with st.lock:
            side  = st.current_side
            qty   = st.entry_qty
            entry = st.entry_price
        if side == "flat":
            lines.append(f"<b>{sym}</b>  already flat")
            continue
        if u.dry_run:
            price = exchange.get_mark_price(sym)
            pnl   = ((price - entry) * qty if side == "long"
                     else (entry - price) * qty) * u.eff_leverage
            with st.lock:
                st.dry_run_balance += pnl
                st.current_side     = "flat"
                st.entry_price      = st.entry_qty = 0.0
                st.entry_time       = None
                st.dry_run_stop     = 0.0
                st.session_pnl     += pnl
                st.session_trades  += 1
            lines.append(f"<b>{sym}</b>  📄 closed  PnL ${pnl:+.2f}")
        else:
            try:
                close_side = "sell" if side == "long" else "buy"
                exchange.cancel_all_stop_orders(sym, api_key=u.api_key, api_secret=u.api_secret)
                exchange.place_market_order(sym, close_side, qty,
                                            api_key=u.api_key, api_secret=u.api_secret)
                price = exchange.get_mark_price(sym)
                pnl   = ((price - entry) * qty if side == "long"
                         else (entry - price) * qty) * u.eff_leverage
                with st.lock:
                    st.current_side   = "flat"
                    st.entry_price    = st.entry_qty = 0.0
                    st.entry_time     = None
                    st.session_pnl   += pnl
                    st.session_trades += 1
                lines.append(f"<b>{sym}</b>  ✅ closed  exit {_fmt_price(price)}  PnL ${pnl:+.2f}")
            except Exception as e:
                lines.append(f"<b>{sym}</b>  ❌ {e}")

    summary = "\n".join(lines)
    u = _user()
    if target == "all":
        text, kb = _screen_status(u, states)
        _reply((summary + "\n\n" + text) if summary else text, kb)
    else:
        sym = target
        if sym in states:
            text, kb = _screen_status_sym(u, states, sym)
            _reply((summary + "\n\n" + text) if summary else text, kb)
        else:
            _reply(summary or "Done.", _kb([_btn("← Menu", "menu")]))


def _cb_pause(args, states):
    target = args[0] if args else "all"
    syms   = list(states.keys()) if target == "all" else [target] if target in states else []
    for sym in syms:
        with states[sym].lock:
            states[sym].paused = True
    if len(syms) == 1:
        _reply(*_screen_status_sym(_user(), states, syms[0]))
    else:
        _reply(*_screen_status(_user(), states))


def _cb_resume(args, states):
    target = args[0] if args else "all"
    syms   = list(states.keys()) if target == "all" else [target] if target in states else []
    for sym in syms:
        with states[sym].lock:
            states[sym].paused = False
            states[sym].halted = False
    if len(syms) == 1:
        _reply(*_screen_status_sym(_user(), states, syms[0]))
    else:
        _reply(*_screen_status(_user(), states))


def _cb_backtest(args, states):
    u       = _user()
    target  = args[0] if args else "all"

    if target == "all":
        sym_strats = {sym: st.strategy_name for sym, st in states.items()}
        _reply(f"⏳ Backtesting {len(states)} pairs... (1-2 min)",
               _kb([_btn("← Menu", "menu")]))
        threading.Thread(
            target=_run_backtest_all_async, args=(sym_strats, u.chat_id), daemon=True
        ).start()
    else:
        sym = target
        if sym not in states:
            _reply(f"❌ {sym} not found.", _kb([_btn("← Menu", "menu")]))
            return
        strat_name = states[sym].strategy_name
        _reply(f"⏳ Backtesting {sym} [{strat_name}]... (15-30s)",
               _kb([_btn("← Menu", "menu")]))
        threading.Thread(
            target=_run_backtest_async, args=(sym, strat_name, u.chat_id), daemon=True
        ).start()


def _cb_myaccount(args, states):
    _reply(*_screen_myaccount(_user()))


def _cb_help(args, states):
    _reply(_help_text(), _kb([_btn("← Menu", "menu")]))


# ══════════════════════════════════════════════════════════════════════════════
# Callback dispatch table
# ══════════════════════════════════════════════════════════════════════════════

_CB: dict = {
    "menu":               _cb_menu,
    "status":             _cb_status,
    "status_sym":         _cb_status_sym,
    "balance":            _cb_balance,
    "position":           _cb_position,
    "settings":           _cb_settings,
    "settings_reset_all": _cb_settings_reset_all,
    "set_pick":           _cb_set_pick,
    "set_val":            _cb_set_val,
    "set_reset":          _cb_set_reset,
    "set_custom":         _cb_set_custom,
    "strategy_menu":      _cb_strategy_menu,
    "strategy_sym":       _cb_strategy_sym,
    "strategy_all":       _cb_strategy_all,
    "strategy_set":       _cb_strategy_set,
    "dryrun_menu":        _cb_dryrun_menu,
    "dryrun":             _cb_dryrun,
    "pairs_menu":         _cb_pairs_menu,
    "pairs_remove":       _cb_pairs_remove,
    "markets":            _cb_markets,
    "markets_noop":       lambda a, s: None,
    "mkt_add":            _cb_mkt_add,
    "close_confirm":      _cb_close_confirm,
    "close_exec":         _cb_close_exec,
    "pause":              _cb_pause,
    "resume":             _cb_resume,
    "backtest":           _cb_backtest,
    "ai_menu":            _cb_ai_menu,
    "ai_detail":          _cb_ai_detail,
    "ai_retrain":         _cb_ai_retrain,
    "myaccount":          _cb_myaccount,
    "help":               _cb_help,
}


# ══════════════════════════════════════════════════════════════════════════════
# Public / account screens (no subscription needed)
# ══════════════════════════════════════════════════════════════════════════════

def _screen_myaccount(u: UserRecord):
    status = "✅ ACTIVE" if u.is_active() else "❌ EXPIRED / NOT PAID"
    admin  = "  👑 ADMIN" if u.is_admin else ""
    days   = u.days_remaining()
    expiry = datetime.fromisoformat(u.sub_expiry).strftime("%Y-%m-%d") if u.sub_expiry else "—"
    keys   = "✅ Set" if u.has_keys() else "❌ Not set"
    mode   = "📄 Paper" if u.dry_run else "⚡ Live"

    text = (
        f"<b>👤 My Account</b>{admin}\n\n"
        f"Status:   {status}\n"
        f"Expires:  {expiry}  ({days}d)\n"
        f"API Keys: {keys}\n"
        f"Mode:     {mode}"
    )
    rows = []
    if not u.is_active():
        rows.append([_btn("💳 Subscribe ($10/month)", "pay_info")])
    if not u.has_keys():
        rows.append([_btn("🔑 Set API Keys", "setkeys_info")])
    rows.append([_btn("← Menu" if u.is_active() and u.has_keys() else "← Start", "menu")])
    return text, _kb(*rows)


def _help_text() -> str:
    return (
        "<b>📋 Commands</b>\n\n"
        "<b>Account</b>\n"
        "/start  /myaccount  /pay  /verifypayment  /setkeys\n\n"
        "<b>Trading (also available via /menu buttons)</b>\n"
        "/status [SYM]  /balance  /position\n"
        "/close [SYM|all]  /pause [SYM|all]  /resume [SYM|all]\n"
        "/backtest [SYM]\n\n"
        "<b>Settings</b>\n"
        "/set leverage 10  /set adx 20  /set stop 2.5\n"
        "/set risk 1.5     /set min 10  /set max 1000\n"
        "/set &lt;param&gt; default  — restore global default\n\n"
        "<b>Admin only</b>\n"
        "/users  /grantaccess &lt;id&gt; [days]  /revokeaccess &lt;id&gt;"
    )


# ══════════════════════════════════════════════════════════════════════════════
# Async backtest helpers (run in background thread, use _send_to)
# ══════════════════════════════════════════════════════════════════════════════

def _run_backtest_async(symbol: str, strategy_name: str, chat_id: int) -> None:
    try:
        from backtest import fetch_history, run_backtest, _calc_metrics
        candles = fetch_history(symbol, config.TIMEFRAME)
        if len(candles) < 60:
            _send_to(chat_id, f"❌ Not enough data for {symbol}")
            return
        result = run_backtest(candles, use_regime_filter=True, strategy_name=strategy_name)
        if not result["trades"]:
            _send_to(chat_id, f"No trades in backtest for {symbol}")
            return
        m = _calc_metrics(result)
        _send_to(chat_id,
            f"<b>📈 Backtest — {symbol}</b>  [{strategy_name}]\n"
            f"Period: {datetime.fromtimestamp(m['first_ts']).date()} → "
            f"{datetime.fromtimestamp(m['last_ts']).date()}\n\n"
            f"Trades:   {m['trades']}  ({m['filtered']} filtered)\n"
            f"Win rate: {m['win_rate']:.1f}%\n"
            f"Return:   {m['total_return']:+.1f}%\n"
            f"Max DD:   {m['max_dd']:.1f}%\n"
            f"Sharpe:   {m['sharpe']:.2f}\n"
            f"P.Factor: {m['profit_factor']:.2f}"
        )
    except Exception as e:
        _send_to(chat_id, f"❌ Backtest error ({symbol}): {e}")


def _run_backtest_all_async(sym_strats: dict, chat_id: int) -> None:
    from backtest import fetch_history, run_backtest, _calc_metrics
    rows = []
    for sym, strat_name in sym_strats.items():
        try:
            candles = fetch_history(sym, config.TIMEFRAME)
            if len(candles) < 60:
                rows.append(f"⚪ {sym}: not enough data")
                continue
            result = run_backtest(candles, use_regime_filter=True, strategy_name=strat_name)
            if not result["trades"]:
                rows.append(f"⚪ {sym}: no trades")
                continue
            m     = _calc_metrics(result)
            emoji = "✅" if m["total_return"] > 0 else "🔴"
            rows.append(
                f"{emoji} <b>{sym}</b>  {m['total_return']:+.1f}%  "
                f"Sharpe {m['sharpe']:.2f}  WR {m['win_rate']:.0f}%  {m['trades']}t"
            )
        except Exception as e:
            rows.append(f"❌ {sym}: {e}")
    _send_to(chat_id, "<b>📈 Backtest — All Pairs</b>\n\n" + "\n".join(rows))


# ══════════════════════════════════════════════════════════════════════════════
# Text command handlers (/cmd style — still supported for power users)
# ══════════════════════════════════════════════════════════════════════════════

def _cmd_start(_args, _states):
    u = _user()
    if u and u.is_active() and u.has_keys():
        return _screen_menu(u, _states)
    wallet = config.PAYMENT_WALLET or "NOT CONFIGURED — contact admin"
    if u and u.is_active():
        return (
            "⚠️ <b>Set your CoinEx API keys to start:</b>\n"
            "/setkeys &lt;api_key&gt; &lt;api_secret&gt;\n\n"
            "<i>Get your key: CoinEx → Account → API Management\n"
            "Required permissions: Read account + Trade futures</i>",
            None,
        )
    return (
        "👋 <b>Welcome to the CoinEx Trading Bot!</b>\n\n"
        "1️⃣ <b>Pay $10 USDT/month</b> (BSC/BEP20):\n"
        f"   <code>{wallet}</code>\n\n"
        "2️⃣ /verifypayment &lt;tx_hash&gt;\n"
        "3️⃣ /setkeys &lt;api_key&gt; &lt;api_secret&gt;\n\n"
        "/pay — payment instructions  |  /myaccount — your status",
        None,
    )


def _cmd_pay(_args, _states):
    wallet = config.PAYMENT_WALLET or "NOT CONFIGURED"
    return (
        "<b>💳 Subscribe — $10 USDT/month</b>\n\n"
        "Send on <b>BSC (BEP20)</b> only:\n"
        f"<code>{wallet}</code>\n\n"
        "1. Send 10 USDT → copy the tx hash\n"
        "2. /verifypayment &lt;tx_hash&gt;\n"
        "3. /setkeys &lt;api_key&gt; &lt;api_secret&gt;\n\n"
        "<i>⚠️ BEP20 only. ETH/TRC20 will be lost.</i>",
        None,
    )


def _cmd_verifypayment(args, _states):
    if not args:
        return "Usage: /verifypayment &lt;tx_hash&gt;"
    tx = args[0].strip()
    if not tx.startswith("0x") or len(tx) != 66:
        return "❌ Invalid tx hash format."
    if tx.lower() in users_module.db.all_tx_hashes():
        return "❌ This transaction has already been used."
    _send("⏳ Verifying on BSC...")
    u = _user()
    ok, msg = payment.verify_bsc_payment(tx)
    if ok:
        u.verified_txs = list(u.verified_txs or []) + [tx.lower()]
        users_module.db.update(u)
        u = users_module.db.extend_subscription(u.chat_id)
        expiry = datetime.fromisoformat(u.sub_expiry).strftime("%Y-%m-%d")
        return (
            f"{msg}\n\n🎉 <b>Activated!</b> Expires {expiry}\n\n"
            "Set your keys: /setkeys &lt;api_key&gt; &lt;api_secret&gt;"
        )
    return msg


def _cmd_setkeys(args, _states):
    if len(args) < 2:
        return (
            "Usage: /setkeys &lt;api_key&gt; &lt;api_secret&gt;\n\n"
            "<i>Get your key: CoinEx → Account → API Management\n"
            "Required permissions: Read account + Trade futures</i>"
        )
    api_key, api_secret = args[0], args[1]
    if len(api_key) < 8 or len(api_secret) < 8:
        return "❌ Key/secret look too short."
    try:
        bal = exchange.get_account_balance("USDT", api_key=api_key, api_secret=api_secret)
    except Exception as e:
        return f"❌ API key test failed: {e}"
    u            = _user()
    u.api_key    = api_key
    u.api_secret = api_secret
    users_module.db.update(u)
    return (
        f"✅ <b>API keys saved</b>\n"
        f"Futures balance: ${bal:,.4f} USDT\n\n"
        "Use /menu to start trading."
    )


def _cmd_myaccount(_args, states):
    return _screen_myaccount(_user())


def _cmd_menu(_args, states):
    return _screen_menu(_user(), states)


def _cmd_status(args, states):
    if not args:
        return _screen_status(_user(), states)
    sym = _resolve(args[0], states)
    if not sym:
        return f"❌ Unknown symbol '{args[0]}'"
    return _screen_status_sym(_user(), states, sym)


def _cmd_balance(_args, states):
    u = _user()
    try:
        bal = exchange.get_account_balance("USDT", api_key=u.api_key, api_secret=u.api_secret)
        for st in states.values():
            with st.lock:
                st.last_balance = bal
        return f"💰 Balance: <b>${bal:,.4f} USDT</b>"
    except Exception as e:
        return f"❌ {e}"


def _cmd_close(args, states):
    target = "all"
    if args:
        sym = _resolve(args[0].upper(), states)
        target = sym if sym else "all"
    _cb_close_confirm([target], states)


def _cmd_set(args, _states):
    if len(args) < 2:
        return (
            "Usage: /set &lt;param&gt; &lt;value|default&gt;\n\n"
            "  leverage · adx · stop · risk · min · max\n"
            "  /set leverage 10\n"
            "  /set leverage default  ← restore global"
        )
    key     = args[0].lower()
    val_str = args[1].lower()
    u       = _user()

    param_map = {
        "leverage": "leverage",
        "adx":      "adx",
        "stop":     "atr_stop",
        "risk":     "risk",
        "min":      "min_pos",
        "max":      "max_pos",
    }
    param = param_map.get(key)
    if not param:
        return f"❌ Unknown param '{key}'. Try: leverage adx stop risk min max"

    meta = _PARAM_META[param]
    attr = meta["attr"]

    if val_str == "default":
        setattr(u, attr, None)
        users_module.db.update(u)
        return f"↩️ {key} reset to global default ({meta['fmt'](meta['cfg']())})"

    try:
        val = meta["conv"](val_str)
        lo, hi = meta["bounds"]
        if not (lo <= val <= hi):
            return f"❌ {key} must be between {lo} and {hi}."
        setattr(u, attr, val)
        users_module.db.update(u)
        return f"✅ Your {key} → {meta['fmt'](val)}"
    except ValueError:
        return f"❌ Invalid value: {val_str}"


def _cmd_backtest(args, states):
    u = _user()
    if not args or args[0].lower() == "all":
        sym_strats = {sym: st.strategy_name for sym, st in states.items()}
        threading.Thread(
            target=_run_backtest_all_async, args=(sym_strats, u.chat_id), daemon=True
        ).start()
        return f"⏳ Backtesting {len(states)} pairs... (1-2 min)"
    sym = next((s for s in states if s.startswith(args[0].upper())), None)
    if not sym:
        return f"❌ Unknown symbol '{args[0]}'"
    strat_name = states[sym].strategy_name
    threading.Thread(
        target=_run_backtest_async, args=(sym, strat_name, u.chat_id), daemon=True
    ).start()
    return f"⏳ Backtesting {sym}... (15-30s)"


def _cmd_dryrun(args, states):
    if args and args[0].lower() == "balance" and len(args) >= 2:
        try:
            bal = float(args[1])
            if bal < 1:
                return "❌ Balance must be at least $1"
            for st in states.values():
                with st.lock:
                    st.dry_run_balance = bal
                    if not st.current_side or st.current_side == "flat":
                        st.peak_balance = bal
            return f"✅ Paper balance set to ${bal:,.2f} per symbol"
        except ValueError:
            return "❌ Invalid amount"
    return _screen_dryrun(_user(), states)


def _cmd_pairs(_args, states):
    return _screen_pairs(_user(), states)


def _cmd_markets(_args, states):
    return _screen_markets(_user(), 0)


def _cmd_strategy(_args, states):
    return _screen_strategy(_user(), states)


def _cmd_config(_args, _states):
    return _screen_settings(_user())


def _cmd_help(_args, _states):
    return _help_text()


# ── Admin text commands ───────────────────────────────────────────────────────

def _cmd_users(_args, _states):
    u = _user()
    if not (u and u.is_admin):
        return "❌ Admin only."
    all_u = users_module.db.all_users()
    lines = [f"<b>👥 Users ({len(all_u)})</b>\n"]
    for usr in sorted(all_u, key=lambda x: x.created_at):
        icon = "👑" if usr.is_admin else ("✅" if usr.is_active() else "❌")
        name = usr.username or str(usr.chat_id)
        days = f"  {usr.days_remaining()}d" if not usr.is_admin and usr.is_active() else ""
        keys = " 🔑" if usr.has_keys() else ""
        lines.append(f"  {icon} <code>{usr.chat_id}</code>  {name}{days}{keys}")
    lines.append("\n<i>/grantaccess &lt;id&gt; [days]  |  /revokeaccess &lt;id&gt;</i>")
    return "\n".join(lines)


def _cmd_grantaccess(args, _states):
    u = _user()
    if not (u and u.is_admin):
        return "❌ Admin only."
    if not args:
        return "Usage: /grantaccess &lt;chat_id&gt; [days]"
    try:
        target_id = int(args[0])
    except ValueError:
        return "❌ Invalid chat_id."
    days = int(args[1]) if len(args) >= 2 and args[1].isdigit() else 30
    users_module.db.get_or_create(target_id)
    users_module.db.extend_subscription(target_id, days)
    target = users_module.db.get(target_id)
    expiry = datetime.fromisoformat(target.sub_expiry).strftime("%Y-%m-%d")
    _send_to(target_id,
             f"🎉 <b>Access granted!</b> ({days} days)\n"
             f"Expires: {expiry}\n\n"
             "Set your CoinEx API keys:\n/setkeys &lt;api_key&gt; &lt;api_secret&gt;")
    return f"✅ Granted {days}d to {target_id}  (expires {expiry})"


def _cmd_revokeaccess(args, _states):
    u = _user()
    if not (u and u.is_admin):
        return "❌ Admin only."
    if not args:
        return "Usage: /revokeaccess &lt;chat_id&gt;"
    try:
        target_id = int(args[0])
    except ValueError:
        return "❌ Invalid chat_id."
    target = users_module.db.get(target_id)
    if not target:
        return f"❌ User {target_id} not found."
    if target.is_admin:
        return "❌ Cannot revoke admin — edit ADMIN_CHAT_IDS in .env."
    target.sub_expiry = None
    users_module.db.update(target)
    _send_to(target_id, "⚠️ Your subscription has been revoked.")
    return f"✅ Revoked access for {target_id}."


# ── Command registry ──────────────────────────────────────────────────────────

_PUBLIC_CMDS = {
    "/start":          _cmd_start,
    "/help":           _cmd_help,
    "/pay":            _cmd_pay,
    "/verifypayment":  _cmd_verifypayment,
    "/setkeys":        _cmd_setkeys,
    "/myaccount":      _cmd_myaccount,
}

_TRADING_CMDS = {
    "/menu":        _cmd_menu,
    "/status":      _cmd_status,
    "/balance":     _cmd_balance,
    "/close":       _cmd_close,
    "/backtest":    _cmd_backtest,
    "/dryrun":      _cmd_dryrun,
    "/pairs":       _cmd_pairs,
    "/markets":     _cmd_markets,
    "/strategy":    _cmd_strategy,
    "/config":      _cmd_config,
    "/set":         _cmd_set,
    "/users":       _cmd_users,
    "/grantaccess": _cmd_grantaccess,
    "/revokeaccess":_cmd_revokeaccess,
}


# ══════════════════════════════════════════════════════════════════════════════
# Main dispatch + polling loop
# ══════════════════════════════════════════════════════════════════════════════

def _handle_callback(data: str, chat_id: int, from_obj: dict,
                     message_id: int, all_user_states: dict) -> None:
    _ctx.chat_id    = chat_id
    _ctx.message_id = message_id   # _reply will edit this message
    username = from_obj.get("username") or from_obj.get("first_name") or ""
    user     = users_module.db.get_or_create(chat_id, username)
    _ctx.user = user

    parts   = data.split(":")
    cb_cmd  = parts[0]
    cb_args = parts[1:]

    # Public callbacks (pay info / setkeys info) — no auth needed
    if cb_cmd == "pay_info":
        _reply(_cmd_pay([], {}))
        return

    if not user.is_active():
        wallet = config.PAYMENT_WALLET or "not configured"
        _reply(
            "⛔ Subscription required.\n\n"
            f"Pay $10 USDT (BEP20) to:\n<code>{wallet}</code>\n\n"
            "/pay  /verifypayment &lt;tx_hash&gt;"
        )
        return
    if not user.has_keys():
        _reply("⚠️ Set your CoinEx API keys first:\n/setkeys &lt;api_key&gt; &lt;api_secret&gt;")
        return

    user_states = _ensure_user_states(user, all_user_states)

    handler = _CB.get(cb_cmd)
    if handler:
        try:
            handler(cb_args, user_states)
        except Exception as e:
            log.error(f"Callback error [{chat_id}] {cb_cmd}: {e}", exc_info=True)
            _reply(f"❌ Error: {e}")


def _handle_command(text: str, chat_id: int, from_obj: dict,
                    all_user_states: dict) -> None:
    _ctx.chat_id    = chat_id
    _ctx.message_id = None  # text commands always send new messages
    username = from_obj.get("username") or from_obj.get("first_name") or ""
    user     = users_module.db.get_or_create(chat_id, username)
    _ctx.user = user

    parts = text.strip().split()
    cmd   = parts[0].lower().split("@")[0]
    args  = parts[1:]

    handler = _PUBLIC_CMDS.get(cmd)
    if handler:
        try:
            result = handler(args, {})
            if isinstance(result, tuple):
                _reply(result[0], result[1])
            elif result:
                _reply(result)
        except Exception as e:
            log.error(f"Public cmd error [{chat_id}] {cmd}: {e}", exc_info=True)
            _reply(f"❌ Error: {e}")
        return

    if not user.is_active():
        wallet = config.PAYMENT_WALLET or "not configured"
        _reply(
            "⛔ Subscription required.\n\n"
            f"Pay $10 USDT (BEP20) to:\n<code>{wallet}</code>\n\n"
            "/pay  /verifypayment &lt;tx_hash&gt;"
        )
        return
    if not user.has_keys():
        _reply("⚠️ Set your CoinEx API keys:\n/setkeys &lt;api_key&gt; &lt;api_secret&gt;")
        return

    user_states = _ensure_user_states(user, all_user_states)
    handler     = _TRADING_CMDS.get(cmd)
    if not handler:
        _reply("❓ Unknown command — use /menu")
        return
    try:
        result = handler(args, user_states)
        if isinstance(result, tuple):
            _reply(result[0], result[1])
        elif result:
            _reply(result)
    except Exception as e:
        log.error(f"Command error [{chat_id}] {cmd}: {e}", exc_info=True)
        _reply(f"❌ Error: {e}")


def _safe_handle_callback(data, chat_id, from_obj, message_id, all_user_states):
    try:
        _handle_callback(data, chat_id, from_obj, message_id, all_user_states)
    except Exception as e:
        log.error(f"Callback error [{chat_id}] {data}: {e}", exc_info=True)


def _safe_handle_command(text, chat_id, from_obj, all_user_states):
    try:
        _handle_command(text, chat_id, from_obj, all_user_states)
    except Exception as e:
        log.error(f"Command error [{chat_id}] {text}: {e}", exc_info=True)


def start(all_user_states: dict) -> None:
    _register_commands()

    def _loop():
        offset = 0
        log.info("Telegram graphical UI started")
        while True:
            for upd in _get_updates(offset):
                offset = upd["update_id"] + 1

                cb = upd.get("callback_query")
                if cb:
                    cb_chat = int(cb.get("message", {}).get("chat", {}).get("id", 0))
                    cb_mid  = cb.get("message", {}).get("message_id")
                    cb_from = cb.get("from", {})
                    cb_data = cb.get("data", "").strip()
                    # Answer immediately — removes the Telegram "loading" spinner
                    # without waiting for the handler to finish
                    _answer_callback(cb["id"])
                    if cb_data:
                        threading.Thread(
                            target=_safe_handle_callback,
                            args=(cb_data, cb_chat, cb_from, cb_mid, all_user_states),
                            daemon=True,
                        ).start()
                    continue

                msg      = upd.get("message", {})
                chat_id  = int(msg.get("chat", {}).get("id", 0))
                from_obj = msg.get("from", {})
                text     = msg.get("text", "").strip()
                if not chat_id or not text.startswith("/"):
                    continue
                threading.Thread(
                    target=_safe_handle_command,
                    args=(text, chat_id, from_obj, all_user_states),
                    daemon=True,
                ).start()

    threading.Thread(target=_loop, daemon=True, name="tg-commands").start()
