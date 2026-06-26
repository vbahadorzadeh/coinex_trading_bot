from config import RISK_PER_TRADE, MAX_POSITION_USD, MIN_POSITION_USD, MAX_DRAWDOWN


def position_size_btc(
    balance: float,
    stop_distance: float,
    price: float,
    risk_pct: float = None,
    min_usd: float = None,
    max_usd: float = None,
) -> float:
    """
    Risk a fixed % of balance per trade, clamped between min and max notional.
    Per-user overrides take precedence over global config.
    stop_distance: absolute USD distance from entry to stop.
    Returns BTC quantity to trade.
    """
    risk_usd = balance * (risk_pct if risk_pct is not None else RISK_PER_TRADE)
    btc_qty  = risk_usd / stop_distance

    lo = (min_usd if min_usd is not None else MIN_POSITION_USD) / price
    hi = (max_usd if max_usd is not None else MAX_POSITION_USD) / price
    return max(lo, min(btc_qty, hi))


class DrawdownGuard:
    def __init__(self):
        self.peak_balance: float = 0.0

    def update(self, balance: float) -> None:
        if balance > self.peak_balance:
            self.peak_balance = balance

    def is_halted(self, balance: float) -> bool:
        if self.peak_balance == 0:
            return False
        return (self.peak_balance - balance) / self.peak_balance >= MAX_DRAWDOWN
