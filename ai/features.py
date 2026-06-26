"""
Feature engineering for the AI strategy.
All features are normalized/stationary so the model generalises across price levels.
"""
import numpy as np
import pandas as pd

import ta_impl as ta


def build_features(df: pd.DataFrame,
                   fg_history: dict[str, int] | None = None,
                   fg_score:   int   = 50,
                   funding_rate: float = 0.0) -> pd.DataFrame:
    """
    Build a feature matrix from a candle DataFrame.

    Parameters
    ----------
    df            : candles with columns ts, open, high, low, close, volume
    fg_history    : {date_str: score} from news_cache.get_history() — used for training
    fg_score      : today's Fear & Greed score — used for live inference
    funding_rate  : current futures funding rate (decimal, e.g. 0.0001)

    Returns
    -------
    pd.DataFrame with one feature row per input candle.
    Leading NaN rows (indicator warmup) are dropped.
    Index matches df.index.
    """
    feat = pd.DataFrame(index=df.index)
    c, h, l, v = df["close"], df["high"], df["low"], df["volume"]

    # ── Trend: EMA ratios ────────────────────────────────────────────────────
    ema20  = ta.ema(c, 20)
    ema50  = ta.ema(c, 50)
    ema200 = ta.ema(c, 200)

    feat["ema20_ratio"]  = (c / ema20  - 1).clip(-0.5, 0.5)
    feat["ema50_ratio"]  = (c / ema50  - 1).clip(-0.5, 0.5)
    feat["ema200_ratio"] = (c / ema200 - 1).clip(-0.5, 0.5)
    feat["ema_cross"]    = (ema20 / ema50 - 1).clip(-0.2, 0.2)   # key direction signal
    feat["ema20_slope"]  = ema20.pct_change(3).clip(-0.1, 0.1)
    feat["ema50_slope"]  = ema50.pct_change(3).clip(-0.1, 0.1)

    # ── Momentum: log-returns over multiple lookbacks ────────────────────────
    for period in [1, 3, 6, 12, 24, 48]:
        feat[f"ret_{period}"] = np.log(c / c.shift(period)).clip(-0.5, 0.5)

    # ── ADX: trend strength + direction ──────────────────────────────────────
    adx_df = ta.adx(h, l, c, 14)
    feat["adx"]       = (adx_df["ADX_14"] / 100).clip(0, 1)
    feat["dmi_plus"]  = (adx_df["DMP_14"] / 100).clip(0, 1)
    feat["dmi_minus"] = (adx_df["DMN_14"] / 100).clip(0, 1)
    feat["dmi_diff"]  = ((adx_df["DMP_14"] - adx_df["DMN_14"]) / 100).clip(-1, 1)
    feat["adx_slope"] = adx_df["ADX_14"].diff(5).clip(-30, 30) / 100

    # ── ATR: volatility regime ────────────────────────────────────────────────
    atr14          = ta.atr(h, l, c, 14)
    feat["atr_pct"]   = (atr14 / c).clip(0, 0.2)          # normalised ATR
    feat["atr_ratio"] = (atr14 / ta.ema(atr14, 20)).clip(0, 3)  # vs recent average

    # ── RSI ───────────────────────────────────────────────────────────────────
    rsi14          = ta.rsi(c, 14)
    feat["rsi"]       = (rsi14 / 100).clip(0, 1)
    feat["rsi_slope"] = rsi14.diff(5).clip(-50, 50) / 100

    # ── Bollinger Bands: squeeze / expansion ─────────────────────────────────
    bb             = ta.bbands(c, 20, 2.0)
    feat["bb_width"]  = bb["BBB_20_2.0"].clip(0, 0.5)
    feat["bb_pct"]    = bb["BBP_20_2.0"].clip(-0.5, 1.5)
    feat["bb_slope"]  = bb["BBB_20_2.0"].diff(5).clip(-0.1, 0.1)

    # ── Volume ────────────────────────────────────────────────────────────────
    vol_ma         = v.rolling(20).mean().replace(0, np.nan)
    feat["vol_ratio"]  = (v / vol_ma).clip(0, 10)
    feat["vol_slope"]  = vol_ma.pct_change(5).clip(-2, 2)

    # ── Candle structure ──────────────────────────────────────────────────────
    body            = ((c - df["open"]).abs() / c).clip(0, 0.2)
    hl_range        = ((h - l) / c).clip(0, 0.2)
    feat["candle_body"]  = body
    feat["candle_range"] = hl_range
    feat["candle_color"] = np.sign(c - df["open"]).astype(float)

    # ── MACD histogram ────────────────────────────────────────────────────────
    macd_df         = ta.macd(c, 12, 26, 9)
    hist_col        = "MACDh_12_26_9"
    feat["macd_hist"] = (macd_df[hist_col] / c).clip(-0.05, 0.05)
    feat["macd_slope"] = macd_df[hist_col].diff(3).clip(-0.01, 0.01) / (c + 1e-8)

    # ── Time features (session / day-of-week patterns) ────────────────────────
    if "ts" in df.columns:
        ts_dt = pd.to_datetime(df["ts"], unit="s", utc=True)
        feat["hour_sin"] = np.sin(2 * np.pi * ts_dt.dt.hour / 24)
        feat["hour_cos"] = np.cos(2 * np.pi * ts_dt.dt.hour / 24)
        feat["dow_sin"]  = np.sin(2 * np.pi * ts_dt.dt.dayofweek / 7)
        feat["dow_cos"]  = np.cos(2 * np.pi * ts_dt.dt.dayofweek / 7)

    # ── External: Fear & Greed ────────────────────────────────────────────────
    if fg_history and "ts" in df.columns:
        ts_dt = pd.to_datetime(df["ts"], unit="s", utc=True)
        date_strs = ts_dt.dt.strftime("%Y-%m-%d")
        feat["fear_greed"] = date_strs.map(fg_history).fillna(fg_score).astype(float) / 100
    else:
        feat["fear_greed"] = float(fg_score) / 100

    # ── External: funding rate ────────────────────────────────────────────────
    feat["funding_rate"] = float(funding_rate)

    return feat.dropna()
