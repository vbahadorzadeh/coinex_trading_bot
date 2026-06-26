"""
Backward-compatibility shim — delegates to whichever strategy is set in config.STRATEGY.
Callers that import strategy.build_dataframe / get_signal / etc. continue to work unchanged.
"""
import config
from strategies import get_strategy as _get


def _s():
    return _get(config.STRATEGY)


def build_dataframe(candles):
    return _s().build_dataframe(candles)


def get_signal(df):
    return _s().get_signal(df)


def get_stop_price(df, signal):
    return _s().get_stop_price(df, signal)


def is_trending(df, adx_min=None):
    return _s().is_trending(df)
