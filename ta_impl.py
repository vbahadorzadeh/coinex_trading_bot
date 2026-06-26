"""
Pure pandas/numpy technical indicators — replaces pandas_ta.
Avoids the numba dependency which is incompatible with Python 3.14+.
"""
import numpy as np
import pandas as pd


def _wilder(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(alpha=1.0 / period, adjust=False).mean()


def ema(series: pd.Series, length: int = 20, **_) -> pd.Series:
    return series.ewm(span=length, adjust=False).mean()


def atr(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14, **_) -> pd.Series:
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    return _wilder(tr, length)


def adx(high: pd.Series, low: pd.Series, close: pd.Series, length: int = 14, **_) -> pd.DataFrame:
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)

    up = high.diff()
    dn = -low.diff()

    plus_dm = pd.Series(
        np.where((up > dn) & (up > 0), up, 0.0), index=close.index
    )
    minus_dm = pd.Series(
        np.where((dn > up) & (dn > 0), dn, 0.0), index=close.index
    )

    atr_w    = _wilder(tr, length)
    plus_di  = 100 * _wilder(plus_dm,  length) / atr_w
    minus_di = 100 * _wilder(minus_dm, length) / atr_w

    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    adx_val = _wilder(dx.fillna(0), length)

    return pd.DataFrame(
        {
            f"ADX_{length}": adx_val,
            f"DMP_{length}": plus_di,
            f"DMN_{length}": minus_di,
        },
        index=close.index,
    )


def rsi(close: pd.Series, length: int = 14, **_) -> pd.Series:
    delta    = close.diff()
    gain     = _wilder(delta.clip(lower=0), length)
    loss     = _wilder((-delta).clip(lower=0), length)
    rs       = gain / loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def bbands(close: pd.Series, length: int = 20, std: float = 2.0, **_) -> pd.DataFrame:
    mid   = close.rolling(length).mean()
    sigma = close.rolling(length).std(ddof=0)
    upper = mid + std * sigma
    lower = mid - std * sigma
    tag   = f"{length}_{std:.1f}"
    return pd.DataFrame({
        f"BBU_{tag}": upper,
        f"BBM_{tag}": mid,
        f"BBL_{tag}": lower,
        f"BBB_{tag}": (upper - lower) / mid.replace(0, np.nan),   # bandwidth
        f"BBP_{tag}": (close - lower) / (upper - lower).replace(0, np.nan),  # %B
    }, index=close.index)


def macd(
    close: pd.Series,
    fast: int = 12,
    slow: int = 26,
    signal: int = 9,
    **_,
) -> pd.DataFrame:
    fast_ema    = close.ewm(span=fast,   adjust=False).mean()
    slow_ema    = close.ewm(span=slow,   adjust=False).mean()
    macd_line   = fast_ema - slow_ema
    signal_line = macd_line.ewm(span=signal, adjust=False).mean()
    hist        = macd_line - signal_line

    tag = f"MACD_{fast}_{slow}_{signal}"
    return pd.DataFrame(
        {
            tag:                             macd_line,
            f"MACDh_{fast}_{slow}_{signal}": hist,
            f"MACDs_{fast}_{slow}_{signal}": signal_line,
        },
        index=close.index,
    )
