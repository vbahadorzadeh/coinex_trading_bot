"""
3-class forward-looking labeler for AI training.

For each candle at row i, checks BOTH long and short scenarios independently:
  - Long scenario: would price rise atr_mult×ATR before falling atr_mult×ATR?
  - Short scenario: would price fall atr_mult×ATR before rising atr_mult×ATR?

Label mapping (LightGBM class indices):
  0 = short opportunity  (short would have worked, long would not)
  1 = flat / choppy      (neither worked within max_bars)
  2 = long opportunity   (long would have worked, short would not)
  NaN = ambiguous        (both worked — excluded from training)

The AI learns to generate independent long/short/flat signals
without being tied to any base strategy's direction bias.
"""

import numpy as np
import pandas as pd

import ta_impl as ta


def add_labels(df: pd.DataFrame,
               atr_mult: float = 2.0,
               max_bars: int   = 20) -> pd.Series:
    """
    Parameters
    ----------
    df        : candle DataFrame (ts, open, high, low, close, volume)
    atr_mult  : target/stop distance = atr_mult × ATR  (both directions)
    max_bars  : look-forward window; rows with no outcome in window → NaN

    Returns
    -------
    pd.Series of float (0.0=short / 1.0=flat / 2.0=long / NaN), same index as df.
    """
    atr_series = ta.atr(df["high"], df["low"], df["close"], 14)

    closes   = df["close"].values
    highs    = df["high"].values
    lows     = df["low"].values
    atr_vals = atr_series.values
    n        = len(df)
    labels   = np.full(n, np.nan)

    for i in range(n - max_bars):
        atr_i = atr_vals[i]
        if np.isnan(atr_i) or atr_i <= 0:
            continue

        c = closes[i]
        long_target  = c + atr_mult * atr_i
        long_stop    = c - atr_mult * atr_i
        short_target = c - atr_mult * atr_i
        short_stop   = c + atr_mult * atr_i

        long_ok = short_ok = None

        for j in range(i + 1, i + max_bars + 1):
            if long_ok is None:
                if highs[j] >= long_target:
                    long_ok = True
                elif lows[j] <= long_stop:
                    long_ok = False
            if short_ok is None:
                if lows[j] <= short_target:
                    short_ok = True
                elif highs[j] >= short_stop:
                    short_ok = False
            if long_ok is not None and short_ok is not None:
                break

        long_ok  = long_ok  if long_ok  is not None else False
        short_ok = short_ok if short_ok is not None else False

        if long_ok and not short_ok:
            labels[i] = 2.0   # long opportunity
        elif short_ok and not long_ok:
            labels[i] = 0.0   # short opportunity
        elif not long_ok and not short_ok:
            labels[i] = 1.0   # flat / choppy
        # Both worked → NaN (very volatile candle, ambiguous — exclude)

    return pd.Series(labels, index=df.index, name="label")
