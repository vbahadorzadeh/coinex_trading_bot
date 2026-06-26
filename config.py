import os
from dotenv import load_dotenv

load_dotenv()

# CoinEx API credentials
API_KEY = os.getenv("COINEX_API_KEY", "")
API_SECRET = os.getenv("COINEX_API_SECRET", "")

# Trading params
SYMBOLS = [
    "BTCUSDT",    # $255M/day — king, most liquid
    "ETHUSDT",    # $179M/day — essential
    "SOLUSDT",    #   $9M/day — strong multi-week trends
    "XRPUSDT",    #   $7M/day — liquid, trends on news cycles
    "DOGEUSDT",   #   $6M/day — retail-driven, surprisingly trendy
    "BNBUSDT",    #   $4M/day — steady, liquid
    "AVAXUSDT",   #   $3M/day — good momentum bursts
    "ADAUSDT",    #   $3M/day — slow but clean trends
    "LINKUSDT",   #   $1M/day — famous for extended moves
    "SUIUSDT",    #   $2M/day — newer but trending well
]
LEVERAGE = 5
TIMEFRAME = "4hour"         # CoinEx kline interval
EMA_FAST = 20
EMA_SLOW = 50
ATR_PERIOD = 14
ATR_STOP_MULT = 2.0         # Stop = entry ± ATR_STOP_MULT * ATR
RISK_PER_TRADE = 0.01       # 1% of account per trade

# Regime filter (ADX)
ADX_PERIOD = 14
ADX_TREND_MIN = 19          # Only open trades when ADX > this (strong trend)
ADX_CHOPPY_MAX = 20         # Market considered choppy below this

# Safety limits
MAX_DRAWDOWN = 0.10         # Halt bot if account drops 10% from peak
MAX_POSITION_USD = 500      # Hard cap on single position notional
MIN_POSITION_USD = 5.0      # Floor — never open smaller than this notional

# Strategy
STRATEGY = "ema_crossover"  # active strategy (see strategies/ for options)

# Dry run (paper trading)
DRY_RUN = False             # When True, orders are simulated — no real money used
DRY_RUN_BALANCE = 1000.0    # Starting paper balance per symbol

# Telegram
TELEGRAM_TOKEN   = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

# Multi-user: comma-separated Telegram chat IDs that get free admin access.
# Falls back to TELEGRAM_CHAT_ID so existing single-user setups work unchanged.
_admin_raw    = os.getenv("ADMIN_CHAT_IDS", os.getenv("TELEGRAM_CHAT_ID", ""))
ADMIN_CHAT_IDS: list[int] = [
    int(x.strip()) for x in _admin_raw.split(",") if x.strip().lstrip("-").isdigit()
]

# BSC wallet address users pay $10 USDT (BEP20) to each month.
PAYMENT_WALLET  = os.getenv("PAYMENT_WALLET", "")
# Free API key works for low volume; get one at bscscan.com/apis
BSCSCAN_API_KEY = os.getenv("BSCSCAN_API_KEY", "")

# CoinEx API
REST_BASE = "https://api.coinex.com/v2"
WS_URL = "wss://socket.coinex.com/"

# ── AI strategy ──────────────────────────────────────────────────────────────
AI_MODEL_DIR          = "ai_models"   # relative to project root
AI_RETRAIN_DAYS       = 7             # retrain every N days automatically
AI_CONFIDENCE_MIN     = 0.60          # min model P(success) to open a trade
AI_MAX_BARS           = 20            # forward bars used when labeling history
AI_TEST_WINDOW_DAYS   = 60            # days held out for walk-forward validation
AI_MIN_TRAIN_SAMPLES  = 50            # refuse to train if fewer labeled rows exist
AI_HISTORY_PAGES      = 3             # pages × 1000 candles fetched for training
