import math
import pandas as pd
import ta_impl as ta

import config
from .base import Strategy

_FAST, _SLOW, _SIG = 12, 26, 9
_MACD_COL  = f"MACD_{_FAST}_{_SLOW}_{_SIG}"
_SIGNAL_COL = f"MACDs_{_FAST}_{_SLOW}_{_SIG}"


class MACDCrossoverStrategy(Strategy):
    name        = "macd_crossover"
    description = "MACD(12,26,9) crossover — fires on signal-line crossings, ATR stop, ADX regime filter"

    def build_dataframe(self, candles: list[dict]) -> pd.DataFrame:
        df      = pd.DataFrame(candles)
        macd_df = ta.macd(df["close"], fast=_FAST, slow=_SLOW, signal=_SIG)
        df["macd"]   = macd_df[_MACD_COL]
        df["macd_s"] = macd_df[_SIGNAL_COL]
        df["atr"]    = ta.atr(df["high"], df["low"], df["close"], length=config.ATR_PERIOD)
        adx_df       = ta.adx(df["high"], df["low"], df["close"], length=config.ADX_PERIOD)
        df["adx"]    = adx_df[f"ADX_{config.ADX_PERIOD}"]
        return df

    def get_signal(self, df: pd.DataFrame) -> str:
        if len(df) < 2:
            return "flat"
        prev, curr = df.iloc[-2], df.iloc[-1]
        if pd.isna(curr["macd"]) or pd.isna(curr["macd_s"]):
            return "flat"
        prev_bull = prev["macd"] > prev["macd_s"]
        curr_bull = curr["macd"] > curr["macd_s"]
        if not prev_bull and curr_bull:
            return "long"
        if prev_bull and not curr_bull:
            return "short"
        return "flat"

    def get_stop_price(self, df: pd.DataFrame, signal: str,
                       atr_mult: float = None) -> float:
        mult  = atr_mult if atr_mult is not None else config.ATR_STOP_MULT
        last  = df.iloc[-1]
        price = float(last["close"])
        atr   = float(last["atr"])
        return (price - mult * atr if signal == "long" else price + mult * atr)

    def is_trending(self, df: pd.DataFrame, adx_min: float = None) -> bool:
        threshold = adx_min if adx_min is not None else config.ADX_TREND_MIN
        adx = df.iloc[-1].get("adx") if "adx" in df.columns else None
        if adx is None or (isinstance(adx, float) and math.isnan(adx)):
            return False
        return float(adx) >= threshold
