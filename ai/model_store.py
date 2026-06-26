"""
Thread-safe model registry.
Models are saved as .pkl files in AI_MODEL_DIR and hot-swapped in memory.
"""
import logging
import pickle
import threading
from pathlib import Path

import config

log      = logging.getLogger(__name__)
_lock    = threading.Lock()
_models: dict[str, tuple] = {}   # symbol → (model, feature_names, metadata)

MODEL_DIR = Path(__file__).parent.parent / config.AI_MODEL_DIR


def _path(symbol: str) -> Path:
    MODEL_DIR.mkdir(parents=True, exist_ok=True)
    return MODEL_DIR / f"{symbol}.pkl"


def save(symbol: str, model, feature_names: list[str], metadata: dict) -> None:
    """Persist model to disk and hot-swap the in-memory reference atomically."""
    path = _path(symbol)
    tmp  = path.with_suffix(".tmp")
    payload = {"model": model, "features": feature_names, "metadata": metadata}
    try:
        with open(tmp, "wb") as f:
            pickle.dump(payload, f, protocol=4)
        tmp.replace(path)      # atomic on POSIX / Windows (Python 3.3+)
    except Exception as e:
        log.error(f"[AI] model_store.save({symbol}): {e}")
        tmp.unlink(missing_ok=True)
        raise

    with _lock:
        _models[symbol] = (model, feature_names, metadata)
    log.info(f"[AI] Model saved: {symbol}  ({path.stat().st_size // 1024} KB)")


def load(symbol: str) -> tuple | None:
    """
    Return (model, feature_names, metadata) or None.
    Checks the in-memory cache first; falls back to disk.
    """
    with _lock:
        if symbol in _models:
            return _models[symbol]

    path = _path(symbol)
    if not path.exists():
        return None

    try:
        with open(path, "rb") as f:
            payload = pickle.load(f)
        entry = (payload["model"], payload["features"], payload["metadata"])
        with _lock:
            _models[symbol] = entry
        return entry
    except Exception as e:
        log.warning(f"[AI] Failed to load model for {symbol}: {e}")
        return None


def exists(symbol: str) -> bool:
    with _lock:
        if symbol in _models:
            return True
    return _path(symbol).exists()


def get_metadata(symbol: str) -> dict | None:
    entry = load(symbol)
    return entry[2] if entry else None


def evict(symbol: str) -> None:
    """Remove from in-memory cache (e.g., after failed retrain)."""
    with _lock:
        _models.pop(symbol, None)
