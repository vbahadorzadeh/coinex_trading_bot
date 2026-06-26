import threading
from datetime import datetime


class BotState:
    """Thread-safe per-symbol state shared between the trading loop and Telegram handler."""

    def __init__(self, symbol: str):
        self.symbol = symbol
        self.lock = threading.Lock()

        # Control
        self.paused = False
        self.halted = False          # True after max drawdown hit

        # Current position
        self.current_side = "flat"
        self.entry_price = 0.0
        self.entry_qty = 0.0
        self.entry_time: datetime | None = None

        # Last cycle snapshot (read by Telegram handler)
        self.last_price = 0.0
        self.last_balance = 0.0
        self.last_adx = 0.0
        self.last_signal = "flat"
        self.last_cycle_time: datetime | None = None

        # Session stats
        self.peak_balance = 0.0
        self.session_trades = 0
        self.session_pnl = 0.0

        # Dry-run (paper trading) state
        from config import DRY_RUN_BALANCE
        self.dry_run_balance = DRY_RUN_BALANCE
        self.dry_run_stop    = 0.0

        # Strategy (per-symbol, switchable at runtime)
        import config
        from strategies import get_strategy
        self.strategy_name = config.STRATEGY
        self.strategy      = get_strategy(config.STRATEGY)
