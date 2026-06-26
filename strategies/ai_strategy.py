"""
AI signal-generator strategy (standalone).

How it works
------------
1. build_dataframe() computes EMA/MACD indicators (for stop price) plus 35 AI
   features stored as _ai_* columns.
2. get_signal() runs the 3-class LightGBM model:
     class 0 = short opportunity, class 1 = flat, class 2 = long opportunity
   It returns "long", "short", or "flat" based on P(class) vs confidence threshold.
3. get_stop_price() uses ATR-based stop (same as EMA strategy).
4. is_trending() always returns True — the AI already learned regime from ADX features.

No model → falls back to EMA crossover signal while waiting for training.

Thread safety
-------------
AIStrategy.prime() must be called once per cycle BEFORE build_dataframe().
It stores per-symbol context in threading.local() so concurrent symbol cycles
in different threads don't interfere.
"""
import threading
import logging

import numpy as np
import pandas as pd

import config
from strategies.base import Strategy
from ai import model_store
from ai.features import build_features

log = logging.getLogger(__name__)

_tl = threading.local()   # per-thread: symbol, fg_score, funding_rate, last_explanation


class AIStrategy(Strategy):
    name        = "ai"
    description = "LightGBM signal generator — independently generates long/short/flat with ATR stop"

    def __init__(self, base_strategy_name: str = "ema_crossover"):
        from strategies import get_strategy
        self._base = get_strategy(base_strategy_name)   # used for stop price & indicators

    # ── Primer (call once per cycle before build_dataframe) ───────────────────

    @staticmethod
    def prime(symbol: str,
              fg_score:     int   = 50,
              funding_rate: float = 0.0,
              ai_confidence: float | None = None) -> None:
        """Store per-cycle context in thread-local storage."""
        _tl.symbol           = symbol
        _tl.fg_score         = fg_score
        _tl.funding_rate     = funding_rate
        _tl.ai_confidence    = (ai_confidence if ai_confidence is not None
                                else config.AI_CONFIDENCE_MIN)
        _tl.last_explanation = None

        # Load historical Fear & Greed so build_features() can use per-date scores
        try:
            from ai import news_cache
            _tl.fg_history = news_cache.get_history()
        except Exception:
            _tl.fg_history = None

    # ── Explanation retrieval (call from bot.py after get_signal) ─────────────

    @staticmethod
    def get_explanation() -> str | None:
        """Return the human-readable AI reasoning from the most recent get_signal() call."""
        return getattr(_tl, "last_explanation", None)

    # ── Strategy interface ────────────────────────────────────────────────────

    def build_dataframe(self, candles: list[dict]) -> pd.DataFrame:
        """Builds EMA/MACD indicators AND pre-computes AI feature columns."""
        df     = self._base.build_dataframe(candles)
        df_raw = pd.DataFrame(candles)

        fg_score     = getattr(_tl, "fg_score",   50)
        funding_rate = getattr(_tl, "funding_rate", 0.0)
        fg_history   = getattr(_tl, "fg_history",  None)

        try:
            feat = build_features(df_raw,
                                  fg_history=fg_history,
                                  fg_score=fg_score,
                                  funding_rate=funding_rate)
            for col in feat.columns:
                df[f"_ai_{col}"] = feat[col].reindex(df.index)
        except Exception as e:
            log.warning(f"[AI] feature build failed: {e}")

        return df

    def get_signal(self, df: pd.DataFrame) -> str:
        symbol = getattr(_tl, "symbol", None)

        # No context set → fall back to base strategy
        if not symbol:
            return self._base.get_signal(df)

        entry = model_store.load(symbol)
        if entry is None:
            _request_training(symbol)
            return self._base.get_signal(df)

        model, feature_names, _ = entry

        last_row = df.iloc[-1]
        ai_cols  = {col[4:]: last_row[col]
                    for col in df.columns
                    if col.startswith("_ai_") and col[4:] in feature_names}

        if len(ai_cols) < len(feature_names) * 0.8:
            log.warning(f"[AI:{symbol}] Feature mismatch — falling back to EMA")
            return self._base.get_signal(df)

        try:
            X     = pd.DataFrame([ai_cols])[feature_names]
            proba = model.predict_proba(X)[0]   # [P(short), P(flat), P(long)]
        except Exception as e:
            log.warning(f"[AI:{symbol}] Inference failed: {e}")
            return self._base.get_signal(df)

        p_short, p_flat, p_long = float(proba[0]), float(proba[1]), float(proba[2])
        threshold = getattr(_tl, "ai_confidence", config.AI_CONFIDENCE_MIN)

        if p_long >= threshold and p_long >= p_short:
            signal = "long"
        elif p_short >= threshold and p_short >= p_long:
            signal = "short"
        else:
            signal = "flat"

        log.info(f"[AI:{symbol}] long={p_long:.2f} short={p_short:.2f} flat={p_flat:.2f} "
                 f"thr={threshold:.2f} → {signal.upper()}")

        _tl.last_explanation = _build_explanation(
            ai_cols, signal, p_long, p_short, p_flat
        )
        return signal

    def get_stop_price(self, df: pd.DataFrame, signal: str,
                       atr_mult: float = None) -> float:
        return self._base.get_stop_price(df, signal, atr_mult=atr_mult)

    def is_trending(self, df: pd.DataFrame, adx_min: float = None) -> bool:
        return True   # AI already learned regime from ADX/DMI features

    def __repr__(self) -> str:
        return f"AIStrategy(base={self._base.name!r})"


def _build_explanation(feat: dict, signal: str,
                       p_long: float, p_short: float, p_flat: float) -> str:
    """Generate a human-readable explanation of the AI's signal decision."""
    # Features are normalised — convert back to display units
    adx      = feat.get("adx",          0.5) * 100
    rsi      = feat.get("rsi",          0.5) * 100
    vol      = feat.get("vol_ratio",    1.0)
    fg       = feat.get("fear_greed",   0.5) * 100
    atr_pct  = feat.get("atr_pct",    0.01) * 100
    bb_w     = feat.get("bb_width",   0.03)
    funding  = feat.get("funding_rate", 0.0)   # already decimal
    ema_x    = feat.get("ema_cross",    0.0)

    conds = []

    # Trend strength
    if adx >= 30:
        conds.append(f"✅ Strong trend (ADX {adx:.0f})")
    elif adx >= 20:
        conds.append(f"⚠️ Moderate trend (ADX {adx:.0f})")
    else:
        conds.append(f"❌ Weak trend (ADX {adx:.0f})")

    # RSI
    if signal == "long":
        if rsi < 30:
            conds.append(f"✅ Oversold RSI {rsi:.0f}")
        elif rsi <= 55:
            conds.append(f"✅ RSI neutral {rsi:.0f}")
        elif rsi < 70:
            conds.append(f"⚠️ RSI elevated {rsi:.0f}")
        else:
            conds.append(f"❌ Overbought RSI {rsi:.0f}")
    else:
        if rsi > 70:
            conds.append(f"✅ Overbought RSI {rsi:.0f}")
        elif rsi >= 45:
            conds.append(f"✅ RSI neutral {rsi:.0f}")
        elif rsi >= 30:
            conds.append(f"⚠️ RSI depressed {rsi:.0f}")
        else:
            conds.append(f"❌ Oversold RSI {rsi:.0f}")

    # Volume
    if vol >= 2.0:
        conds.append(f"✅ Volume surge {vol:.1f}× avg")
    elif vol >= 1.2:
        conds.append(f"✅ Above-avg volume {vol:.1f}×")
    elif vol < 0.7:
        conds.append(f"⚠️ Low volume {vol:.1f}× avg")

    # Fear & Greed
    if fg <= 20:
        mark = "✅" if signal == "long" else "⚠️"
        conds.append(f"{mark} Extreme fear (F&G {fg:.0f})")
    elif fg <= 40:
        mark = "✅" if signal == "long" else "—"
        conds.append(f"{mark} Fear (F&G {fg:.0f})")
    elif fg >= 80:
        mark = "⚠️" if signal == "long" else "✅"
        conds.append(f"{mark} Extreme greed (F&G {fg:.0f})")
    elif fg >= 60:
        conds.append(f"{'—' if signal == 'long' else '✅'} Greed (F&G {fg:.0f})")

    # EMA alignment
    if ema_x > 0.005:
        conds.append("✅ EMA20 > EMA50 (uptrend)")
    elif ema_x < -0.005:
        mark = "⚠️" if signal == "long" else "✅"
        conds.append(f"{mark} EMA20 < EMA50 (downtrend)")

    # BB squeeze
    if bb_w < 0.02:
        conds.append("⚠️ Bollinger squeeze (breakout imminent)")

    # Funding rate (futures only)
    if abs(funding) > 0.0001:
        pct = funding * 100
        if funding > 0:
            mark = "⚠️" if signal == "long" else "✅"
            conds.append(f"{mark} Funding: longs paying {pct:.3f}%")
        else:
            mark = "✅" if signal == "long" else "⚠️"
            conds.append(f"{mark} Funding: shorts paying {abs(pct):.3f}%")

    body = "\n".join(f"  {c}" for c in conds[:6])

    if signal != "flat":
        header = (f"🤖 AI → <b>{signal.upper()}</b>  "
                  f"long {p_long:.0%} · short {p_short:.0%} · flat {p_flat:.0%}")
    else:
        header = (f"🤖 AI → <b>FLAT</b>  "
                  f"long {p_long:.0%} · short {p_short:.0%} · flat {p_flat:.0%}")

    return f"{header}\n{body}"


# ── Background training request queue ─────────────────────────────────────────

_train_queue: set[str] = set()
_train_lock  = threading.Lock()


def _request_training(symbol: str) -> None:
    """Signal the auto-retrainer that this symbol needs a model."""
    with _train_lock:
        _train_queue.add(symbol)


def pop_training_requests() -> list[str]:
    """Called by the retrainer thread to drain pending requests."""
    with _train_lock:
        syms = list(_train_queue)
        _train_queue.clear()
    return syms
