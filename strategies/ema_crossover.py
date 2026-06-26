import math
import pandas as pd
import ta_impl as ta

import config
from .base import Strategy


class EMACrossoverStrategy(Strategy):
    name        = "ema_crossover"
    description = "EMA 20/50 crossover — fires on crossovers only, ATR stop, ADX regime filter"

    def build_dataframe(self, candles: list[dict]) -> pd.DataFrame:
        df = pd.DataFrame(candles)
        df["ema_fast"] = ta.ema(df["close"], length=config.EMA_FAST)
        df["ema_slow"] = ta.ema(df["close"], length=config.EMA_SLOW)
        df["atr"]      = ta.atr(df["high"], df["low"], df["close"], length=config.ATR_PERIOD)
        adx_df         = ta.adx(df["high"], df["low"], df["close"], length=config.ADX_PERIOD)
        df["adx"]      = adx_df[f"ADX_{config.ADX_PERIOD}"]
        return df

    def get_signal(self, df: pd.DataFrame) -> str:
        if len(df) < 2:
            return "flat"
        prev, curr = df.iloc[-2], df.iloc[-1]
        if pd.isna(curr["ema_fast"]) or pd.isna(curr["ema_slow"]):
            return "flat"
        prev_bull = prev["ema_fast"] > prev["ema_slow"]
        curr_bull = curr["ema_fast"] > curr["ema_slow"]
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
