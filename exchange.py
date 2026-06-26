import hashlib
import hmac
import time
import requests
from config import API_KEY, API_SECRET, REST_BASE


_API_PATH_PREFIX = "/v2"  # included in signature but not in REST_BASE


def _make_headers(method: str, path: str, body: str = "",
                  api_key: str = None, api_secret: str = None) -> dict:
    """
    CoinEx v2 signature: HMAC-SHA256(secret, METHOD + /v2/path[?query] + body + timestamp)
    """
    key    = api_key    or API_KEY
    secret = api_secret or API_SECRET
    ts          = str(int(time.time() * 1000))
    signed_path = _API_PATH_PREFIX + path
    sign_str    = method.upper() + signed_path + body + ts
    sig = hmac.new(secret.encode(), sign_str.encode(), hashlib.sha256).hexdigest()
    return {
        "X-COINEX-KEY":       key,
        "X-COINEX-SIGN":      sig,
        "X-COINEX-TIMESTAMP": ts,
        "Content-Type":       "application/json",
    }


def _get(path: str, params: dict = None, auth: bool = False,
         api_key: str = None, api_secret: str = None) -> dict:
    params  = params or {}
    headers = {}
    if auth:
        from urllib.parse import urlencode
        qs          = urlencode(params)
        signed_path = path + ("?" + qs if qs else "")
        headers     = _make_headers("GET", signed_path, api_key=api_key, api_secret=api_secret)
    r = requests.get(REST_BASE + path, params=params, headers=headers, timeout=(5, 10))
    r.raise_for_status()
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"CoinEx error {data.get('code')}: {data.get('message')}")
    return data["data"]


def _post(path: str, payload: dict,
          api_key: str = None, api_secret: str = None) -> dict:
    import json as _json
    body    = _json.dumps(payload, separators=(",", ":"))
    headers = _make_headers("POST", path, body, api_key=api_key, api_secret=api_secret)
    r = requests.post(REST_BASE + path, data=body, headers=headers, timeout=(5, 10))
    r.raise_for_status()
    data = r.json()
    if data.get("code") != 0:
        raise RuntimeError(f"CoinEx error {data.get('code')}: {data.get('message')}")
    return data["data"]


# ── Public endpoints (no credentials needed) ──────────────────────────────────

def get_klines(symbol: str, interval: str, limit: int = 200) -> list[dict]:
    """Return OHLCV candles sorted oldest-first."""
    data = _get("/futures/kline", {
        "market": symbol,
        "period": interval,
        "limit":  limit,
    })
    candles = [
        {
            "ts":     int(c["created_at"]) // 1000,
            "open":   float(c["open"]),
            "close":  float(c["close"]),
            "high":   float(c["high"]),
            "low":    float(c["low"]),
            "volume": float(c["volume"]),
        }
        for c in data
    ]
    return sorted(candles, key=lambda x: x["ts"])


def get_mark_price(symbol: str) -> float:
    data = _get("/futures/ticker", {"market": symbol})
    return float(data[0]["last"])


def get_market_snapshot(symbol: str) -> dict:
    """Single ticker call → price, funding_rate, open_interest_value."""
    data = _get("/futures/ticker", {"market": symbol})
    t    = data[0] if data else {}
    return {
        "price":         float(t.get("last",                  0) or 0),
        "funding_rate":  float(t.get("funding_rate_last",     0) or 0),
        "open_interest": float(t.get("open_interest_value",   0) or 0),
    }


def get_tickers() -> list[dict]:
    """Return all futures tickers sorted by 24h USD volume descending."""
    data    = _get("/futures/ticker")
    tickers = data if isinstance(data, list) else []
    result  = []
    for t in tickers:
        try:
            last  = float(t.get("last",  0) or 0)
            open_ = float(t.get("open",  0) or 0)
            result.append({
                "market": t["market"],
                "last":   last,
                "open":   open_,
                "high":   float(t.get("high",   0) or 0),
                "low":    float(t.get("low",    0) or 0),
                "volume": float(t.get("volume", 0) or 0),
                "value":  float(t.get("value",  0) or 0),
                "change": (last / open_ - 1) * 100 if open_ > 0 else 0.0,
            })
        except (KeyError, TypeError, ValueError):
            continue
    result.sort(key=lambda x: x["value"], reverse=True)
    return result


# ── Authenticated endpoints — accept per-user creds, fall back to config ──────

def get_account_balance(asset: str = "USDT",
                        api_key: str = None, api_secret: str = None) -> float:
    data = _get("/assets/futures/balance", auth=True, api_key=api_key, api_secret=api_secret)
    for item in data:
        if item.get("ccy") == asset:
            return float(item.get("available", 0))
    return 0.0


def get_position(symbol: str,
                 api_key: str = None, api_secret: str = None) -> dict | None:
    data = _get(
        "/futures/pending-position",
        {"market": symbol, "market_type": "FUTURES"},
        auth=True, api_key=api_key, api_secret=api_secret,
    )
    positions = data if isinstance(data, list) else data.get("records", [])
    return positions[0] if positions else None


def set_leverage(symbol: str, leverage: int,
                 api_key: str = None, api_secret: str = None) -> None:
    _post("/futures/adjust-position-leverage", {
        "market":      symbol,
        "market_type": "FUTURES",
        "leverage":    leverage,
        "margin_mode": "cross",
    }, api_key=api_key, api_secret=api_secret)


def place_market_order(symbol: str, side: str, amount: float,
                       api_key: str = None, api_secret: str = None) -> dict:
    return _post("/futures/order", {
        "market":      symbol,
        "market_type": "FUTURES",
        "side":        side,
        "type":        "market",
        "amount":      f"{amount:.6f}",
    }, api_key=api_key, api_secret=api_secret)


def place_stop_order(symbol: str, side: str, amount: float, stop_price: float,
                     api_key: str = None, api_secret: str = None) -> dict:
    return _post("/futures/stop-order", {
        "market":      symbol,
        "market_type": "FUTURES",
        "side":        side,
        "type":        "market",
        "amount":      f"{amount:.6f}",
        "stop_type":   "mark_price",
        "stop_price":  f"{stop_price:.2f}",
    }, api_key=api_key, api_secret=api_secret)


def cancel_all_stop_orders(symbol: str,
                           api_key: str = None, api_secret: str = None) -> None:
    _post("/futures/cancel-all-order", {
        "market":      symbol,
        "market_type": "FUTURES",
    }, api_key=api_key, api_secret=api_secret)
