import logging
import threading
import requests
import config

log = logging.getLogger(__name__)


def _do_send(cid: str, text: str) -> None:
    try:
        requests.post(
            f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/sendMessage",
            json={"chat_id": cid, "text": text, "parse_mode": "HTML"},
            timeout=(5, 10),
        )
    except Exception as e:
        log.warning(f"Telegram send failed (chat {cid}): {e}")


def send(text: str, chat_id: int | str = None) -> None:
    """Non-blocking: dispatches the HTTP call in a daemon thread."""
    if not config.TELEGRAM_TOKEN:
        return
    cid = str(chat_id) if chat_id else config.TELEGRAM_CHAT_ID
    if not cid:
        return
    threading.Thread(target=_do_send, args=(cid, text), daemon=True).start()


def send_all(text: str, chat_ids: list) -> None:
    for cid in chat_ids:
        send(text, chat_id=cid)


def get_chat_id() -> None:
    if not config.TELEGRAM_TOKEN:
        print("Set TELEGRAM_TOKEN in .env first")
        return
    r = requests.get(
        f"https://api.telegram.org/bot{config.TELEGRAM_TOKEN}/getUpdates", timeout=10
    )
    updates = r.json().get("result", [])
    if not updates:
        print("No messages found. Send any message to your bot first, then retry.")
        return
    chat_id = updates[-1]["message"]["chat"]["id"]
    print(f"Your chat_id: {chat_id}  — add this to TELEGRAM_CHAT_ID in .env")


def _fmt_price(p: float) -> str:
    if p >= 1000:
        return f"${p:,.2f}"
    if p >= 1:
        return f"${p:,.4f}"
    return f"${p:.6f}"


# ── Typed notification helpers ────────────────────────────────────────────────

def trade_opened(symbol: str, side: str, qty: float, entry: float, stop: float,
                 chat_id: int | str = None, dry_run: bool = False,
                 ai_note: str = None) -> None:
    arrow    = "🟢 LONG" if side == "long" else "🔴 SHORT"
    prefix   = "📄 <b>[PAPER]</b> " if dry_run else ""
    stop_pct = abs(stop - entry) / entry * 100
    body = (
        f"{prefix}<b>{arrow} opened — {symbol}</b>\n"
        f"Entry: {_fmt_price(entry)}\n"
        f"Stop:  {_fmt_price(stop)}  ({stop_pct:.2f}%)\n"
        f"Qty:   {qty:.6f}"
    )
    if ai_note:
        body += f"\n\n{ai_note}"
    send(body, chat_id=chat_id)


def trade_closed(symbol: str, side: str, entry: float, exit_price: float, qty: float,
                 chat_id: int | str = None, dry_run: bool = False) -> None:
    pnl     = (exit_price - entry) * qty if side == "long" else (entry - exit_price) * qty
    pnl_pct = (exit_price / entry - 1) * 100 if side == "long" else (entry / exit_price - 1) * 100
    emoji   = "✅" if pnl >= 0 else "❌"
    prefix  = "📄 <b>[PAPER]</b> " if dry_run else ""
    send(
        f"{prefix}<b>{emoji} {side.upper()} closed — {symbol}</b>\n"
        f"Exit: {_fmt_price(exit_price)}\n"
        f"PnL: ${pnl:+.2f} ({pnl_pct:+.2f}%)",
        chat_id=chat_id,
    )


def drawdown_warning(balance: float, peak: float,
                     chat_id: int | str = None) -> None:
    dd = (peak - balance) / peak * 100
    send(
        f"⚠️ <b>Drawdown warning</b>\n"
        f"Balance: ${balance:.2f} (peak ${peak:.2f}, -{dd:.1f}%)",
        chat_id=chat_id,
    )


def bot_halted(balance: float, peak: float,
               chat_id: int | str = None) -> None:
    dd = (peak - balance) / peak * 100
    send(
        f"🛑 <b>BOT HALTED — max drawdown hit</b>\n"
        f"Balance: ${balance:.2f} (peak ${peak:.2f}, -{dd:.1f}%)\n"
        f"Check your account manually.",
        chat_id=chat_id,
    )


def bot_started(symbols: list, timeframe: str, prices: dict = None,
                chat_id: int | str = None) -> None:
    price_lines = ""
    if prices:
        rows = []
        for sym in symbols:
            if sym in prices:
                coin = sym.replace("USDT", "")
                rows.append(f"  {coin:<6} {_fmt_price(prices[sym])}")
        if rows:
            price_lines = "\n\n<b>Prices:</b>\n" + "\n".join(rows)
    send(
        f"🚀 <b>Bot started</b>\n"
        f"Markets: {len(symbols)} pairs  |  TF: {timeframe}"
        f"{price_lines}\n\n"
        f"Type /menu for the control panel.",
        chat_id=chat_id,
    )


def cycle_update(snapshot: list, next_check_str: str,
                 chat_id: int | str = None, dry_run: bool = False) -> None:
    """snapshot: list of (symbol, price, signal, side, adx)"""
    mode  = "  📄 PAPER" if dry_run else ""
    lines = [f"<b>🔄 Cycle done</b>{mode}  Next: {next_check_str}\n"]
    for sym, price, signal, side, adx in snapshot:
        coin   = sym.replace("USDT", "")
        regime = "✅" if adx >= config.ADX_TREND_MIN else "⛔"
        pos    = "●" if side != "flat" else "○"
        tag    = f" [{side.upper()}]" if side != "flat" else ""
        lines.append(
            f"  {pos} {coin:<6} {_fmt_price(price)}  "
            f"{signal.upper()}{tag}  {regime}{adx:.0f}"
        )
    send("\n".join(lines), chat_id=chat_id)


def error_alert(msg: str, chat_id: int | str = None) -> None:
    send(f"🔥 <b>Bot error</b>\n<code>{msg[:400]}</code>", chat_id=chat_id)
