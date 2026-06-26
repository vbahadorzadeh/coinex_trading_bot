"""
Fear & Greed Index cache — alternative.me free API.
Refreshes once per day; serves historical data for training.
"""
import json
import logging
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

log = logging.getLogger(__name__)

_CACHE_FILE = Path(__file__).parent.parent / "ai_models" / "fear_greed.json"
_API        = "https://api.alternative.me/fng/"
_lock       = threading.Lock()
_cache: dict = {}          # {"2024-01-15": 42, ...}
_last_fetch: float = 0.0   # unix time of last successful fetch


def _load_disk() -> None:
    global _cache
    try:
        if _CACHE_FILE.exists():
            _cache = json.loads(_CACHE_FILE.read_text())
    except Exception:
        pass


def _save_disk() -> None:
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_FILE.write_text(json.dumps(_cache))
    except Exception as e:
        log.warning(f"Fear&Greed cache save failed: {e}")


def _fetch() -> None:
    global _last_fetch
    try:
        r = requests.get(_API, params={"limit": 365, "format": "json"},
                         timeout=(5, 10))
        data = r.json().get("data", [])
        with _lock:
            for entry in data:
                dt  = datetime.fromtimestamp(int(entry["timestamp"]), tz=timezone.utc)
                key = dt.strftime("%Y-%m-%d")
                _cache[key] = int(entry["value"])
            _last_fetch = time.time()
            _save_disk()
        log.info(f"Fear&Greed: fetched {len(data)} days of history")
    except Exception as e:
        log.warning(f"Fear&Greed fetch failed: {e}")


def _ensure_fresh() -> None:
    """Refresh if cache is empty or stale (>23 h)."""
    with _lock:
        stale = time.time() - _last_fetch > 23 * 3600
        empty = not _cache
    if stale or empty:
        _fetch()


# ── Public API ────────────────────────────────────────────────────────────────

def init() -> None:
    """Call once at startup to warm the cache from disk and kick off a refresh."""
    _load_disk()
    threading.Thread(target=_fetch, daemon=True, name="fg-fetch").start()


def get_fear_greed(date: str = None) -> int:
    """
    Return Fear & Greed score (0–100) for a given date string 'YYYY-MM-DD'.
    Defaults to today's score.  Returns 50 (neutral) if unavailable.
    """
    _ensure_fresh()
    if date is None:
        date = datetime.now(tz=timezone.utc).strftime("%Y-%m-%d")
    with _lock:
        return _cache.get(date, 50)


def get_history() -> dict[str, int]:
    """Return the full {date: score} dict for use during training."""
    _ensure_fresh()
    with _lock:
        return dict(_cache)
