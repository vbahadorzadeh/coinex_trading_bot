# CoinEx Perpetuals Trading Bot

Automated crypto futures trading bot for CoinEx with a graphical Telegram control panel, EMA/MACD rule-based strategies, an AI signal generator (LightGBM), multi-user subscriptions, and paper trading mode.

---

## Features

- **Graphical Telegram bot** — inline keyboard menus, persistent panel message, real-time status
- **Multiple strategies** — EMA crossover, MACD crossover, or AI signal generator
- **AI signal generator** — LightGBM 3-class model independently generates long/short/flat signals with detailed reasoning in each trade notification
- **ATR-based stop loss** — dynamic stop at entry ± N × ATR, configurable per user
- **ADX regime filter** — only trades in trending conditions (configurable)
- **Paper trading** — full dry-run simulation per user, separate from live trading
- **Multi-user** — each Telegram user has their own API keys, strategy, pairs, and settings
- **BSC USDT subscription** — optional on-chain payment verification (BEP-20 USDT)
- **Drawdown protection** — bot halts automatically if account drops beyond threshold
- **Auto-retraining** — AI models retrain on a schedule in the background
- **10 supported pairs** — BTC, ETH, SOL, XRP, DOGE, BNB, AVAX, ADA, LINK, SUI

---

## Tech stack

| Layer | Technology |
|---|---|
| Exchange | CoinEx v2 REST API (perpetual futures) |
| Language | Python 3.11+ |
| Indicators | Custom pure-pandas/numpy (`ta_impl.py`) |
| AI model | LightGBM + scikit-learn |
| Sentiment | Alternative.me Fear & Greed Index (free) |
| Notifications | Telegram Bot API |
| Payments | BSCScan API — BEP-20 USDT on-chain verification |
| Persistence | JSON files (`users.json`, `ai_models/`, `cache/`) |

---

## Requirements

- Python 3.11+
- A [CoinEx](https://www.coinex.com) account with Futures API keys
- A Telegram bot token ([create one via @BotFather](https://t.me/botfather))
- A BSCScan API key (free) — only needed for subscription payments
- 512 MB RAM minimum (AI training uses ~200 MB)

---

## Quick start (local)

```bash
# 1. Clone
git clone https://github.com/yourname/tradingbot.git
cd tradingbot

# 2. Create virtualenv
python3.11 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

# 3. Install dependencies
pip install -r requirements.txt

# 4. Configure environment
cp .env.example .env
nano .env   # fill in your keys

# 5. Run
python3 bot.py
```

---

## Configuration

Copy `.env.example` to `.env` and fill in the values:

```env
# CoinEx API (Futures — create at coinex.com/account/settings/api)
COINEX_API_KEY=your_api_key
COINEX_API_SECRET=your_api_secret

# Telegram bot token from @BotFather
TELEGRAM_TOKEN=123456789:AABBcc...

# Your Telegram chat ID (send /start to @userinfobot to find it)
TELEGRAM_CHAT_ID=123456789

# Admin chat IDs — get full access without paying (comma-separated)
ADMIN_CHAT_IDS=123456789,987654321

# Subscription wallet — users send $10 USDT (BEP-20) here each month
PAYMENT_WALLET=0xYourBSCWalletAddress

# BSCScan API key (free at bscscan.com/apis) — for payment verification
BSCSCAN_API_KEY=your_bscscan_key
```

Core trading parameters are in `config.py`:

| Parameter | Default | Description |
|---|---|---|
| `SYMBOLS` | 10 pairs | Active trading markets |
| `TIMEFRAME` | `4hour` | Candle interval |
| `LEVERAGE` | `5` | Futures leverage (per user override available) |
| `RISK_PER_TRADE` | `0.01` | 1% of balance risked per trade |
| `ATR_STOP_MULT` | `2.0` | Stop = entry ± 2×ATR |
| `ADX_TREND_MIN` | `19` | Skip trade if ADX below this |
| `MAX_DRAWDOWN` | `0.10` | Halt bot at 10% drawdown from peak |
| `AI_CONFIDENCE_MIN` | `0.60` | Min AI probability to open a trade |
| `AI_RETRAIN_DAYS` | `7` | Retrain AI models every N days |

---

## Telegram bot

Start the bot and send `/menu` (or just `/menu` to the bot) to open the control panel.

### Main screens

| Screen | What it does |
|---|---|
| Status | Live prices, ADX, current positions, session P&L |
| Settings | Leverage, risk %, ADX filter, ATR stop, position limits |
| Strategy | Switch between EMA, MACD, AI |
| Pairs | Add / remove trading pairs |
| Dry run | Enable / disable paper trading |
| AI Models | View model stats, trigger manual retrain |
| Pay | Show subscription wallet address and verify payment |

### Per-user overrides

Each user can independently override:
- Leverage (1–100×)
- Risk per trade (0.1–5%)
- ADX minimum (0–50)
- ATR stop multiplier (0.5–5.0)
- Min/max position size (USD)

---

## Strategies

### EMA crossover (default)

Opens long when EMA20 crosses above EMA50, short when it crosses below.
Filtered by ADX (only trades in trending markets).

```bash
# Switch strategy in Telegram: Settings → Strategy → EMA
# Or set in config.py:
STRATEGY = "ema_crossover"
```

### MACD crossover

Opens long when MACD line crosses above signal line, short when it crosses below.

```bash
STRATEGY = "macd_crossover"
```

### AI signal generator

LightGBM 3-class model trained on historical candles. Independently decides long / short / flat based on 35 features including EMA ratios, RSI, ADX, Bollinger Bands, volume, MACD, Fear & Greed Index, and funding rate.

Trade notifications include AI reasoning:

```
🟢 LONG opened — BTCUSDT
Entry: $64,016
Stop:  $62,850 (1.82%)
Qty:   0.010000

🤖 AI → LONG  long 74% · short 12% · flat 14%
  ⚠️ Moderate trend (ADX 28)
  ✅ RSI neutral 38
  ✅ Volume surge 2.3× avg
  ✅ Fear (F&G 25)
  ✅ EMA20 > EMA50 (uptrend)
  ⚠️ Bollinger squeeze (breakout imminent)
```

**Train a model before using AI strategy:**

```bash
python3 -c "from ai.trainer import train_symbol; train_symbol('BTCUSDT')"
```

Models are saved in `ai_models/` and retrain automatically every 7 days while the bot is running.

---

## Backtesting

```bash
# Backtest default strategy on all configured symbols
python3 backtest.py

# Single symbol
python3 backtest.py --symbol BTCUSDT

# Compare with vs without ADX filter
python3 backtest.py --symbol BTCUSDT --compare

# Sweep ADX thresholds to find the optimal value
python3 backtest.py --symbol BTCUSDT --sweep

# Backtest AI strategy (requires a trained model)
python3 backtest.py --strategy ai --symbol BTCUSDT

# Override strategy for backtest
python3 backtest.py --strategy macd --symbol ETHUSDT

# Re-download all candles (ignore cache)
python3 backtest.py --refresh
```

Sample output:

```
========================================================
  BACKTEST REPORT  |  BTCUSDT  4hour  [ADX filter]
========================================================
  Period:         2025-01-01 → 2025-12-31
  Trades:         47  (18 stopped out)
  Win rate:       57.4%
  Avg win:        $38.20
  Avg loss:       $-22.10
  Profit factor:  1.74
  Total return:   +41.3%  ($1000 → $1413.00)
  Max drawdown:   12.1%
  Sharpe ratio:   1.38
========================================================
```

> Note: AI strategy backtest uses the current trained model. If the model was trained on the same period being backtested, results may be optimistic.

---

## AI model details

The AI strategy trains a **3-class LightGBM classifier** on historical candles:

| Class | Label | Meaning |
|---|---|---|
| 0 | Short | Short trade would have hit target before stop |
| 1 | Flat | No clear direction in the next 20 bars |
| 2 | Long | Long trade would have hit target before stop |

**35 features** — EMA ratios & slopes, log-returns (1/3/6/12/24/48 bars), ADX/DMI, ATR%, RSI, Bollinger Bands, volume ratio/slope, candle body/range/color, MACD histogram, time encoding (sin/cos), Fear & Greed Index, funding rate.

**Training** takes under 10 seconds on a modern CPU. Walk-forward validation (last 60 days held out) prevents data leakage.

---

## Deployment (Linux / systemd)

```bash
# 1. Install Python 3.11
sudo apt update && sudo apt install -y python3.11 python3.11-venv

# 2. Set up project
cd /srv/tradingbot
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 3. Copy your .env from local machine
scp /local/path/.env user@server:/srv/tradingbot/.env
chmod 600 /srv/tradingbot/.env

# 4. Create dedicated user
sudo useradd -r -s /bin/false tradingbot
sudo chown -R tradingbot:tradingbot /srv/tradingbot

# 5. Install systemd service
sudo cp tradingbot.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable tradingbot
sudo systemctl start tradingbot
```

**Monitor:**

```bash
sudo journalctl -u tradingbot -f       # live logs
sudo systemctl status tradingbot       # status
```

**Update:**

```bash
rsync -av --exclude='.venv' --exclude='cache/' user@server:/srv/tradingbot/ .
sudo systemctl restart tradingbot
```

---

## Project structure

```
tradingbot/
├── bot.py               # Main loop — cycles, position management, AI retrainer
├── config.py            # All configuration constants
├── exchange.py          # CoinEx v2 REST API client
├── backtest.py          # Backtesting engine + candle cache
├── state.py             # Per-symbol BotState dataclass
├── users.py             # UserRecord, UserDB — multi-user persistence
├── risk.py              # Position sizing
├── payment.py           # BSC USDT on-chain payment verification
├── ta_impl.py           # Pure pandas/numpy technical indicators
├── telegram_bot.py      # Graphical Telegram bot (inline keyboards)
├── telegram_notify.py   # Non-blocking trade/alert notifications
├── strategies/
│   ├── base.py          # Abstract Strategy interface
│   ├── ema_crossover.py # EMA 20/50 crossover strategy
│   ├── macd_crossover.py# MACD crossover strategy
│   └── ai_strategy.py   # LightGBM signal generator
├── ai/
│   ├── features.py      # 35-feature engineering pipeline
│   ├── labeler.py       # 3-class forward-looking labeler
│   ├── trainer.py       # Walk-forward training + validation
│   ├── model_store.py   # Thread-safe model save/load/hot-swap
│   └── news_cache.py    # Fear & Greed Index history cache
├── ai_models/           # Trained model files (auto-created)
├── cache/               # Candle cache (auto-created)
├── requirements.txt
└── tradingbot.service   # systemd service file
```

---

## Disclaimer

This software is for educational purposes only. Cryptocurrency futures trading involves substantial risk of loss. The AI model's past performance does not guarantee future results. Always test in paper trading mode before using real funds. Use at your own risk.

---

## Donations

If this project was useful to you, donations are appreciated but never required.

**USDT (BEP-20 / BSC)**
```
0x298Db7e278B1c1A96B9659B1fDc5d955657EdFA0
```

**Bitcoin (BTC)**
```
bc1qq6g8gfdp87d2r8zlgq3h98yuqtt3p7g6cp98cm
```

**Ethereum (ETH)**
```
0x298Db7e278B1c1A96B9659B1fDc5d955657EdFA0
```

---

## Status

Sadly, CoinEx has stopped servicing Iranian users. As a result, active development on this project has been paused.

Future development will either stop here or resume targeting another exchange that works with Iranian users. If that happens, this repository will be updated accordingly.
