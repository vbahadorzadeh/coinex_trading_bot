from .base import Strategy
from .ema_crossover import EMACrossoverStrategy
from .macd_crossover import MACDCrossoverStrategy
from .ai_strategy import AIStrategy

REGISTRY: dict[str, type[Strategy]] = {
    "ema_crossover":  EMACrossoverStrategy,
    "macd_crossover": MACDCrossoverStrategy,
    "ai":             AIStrategy,
}

# Aliases users can type in Telegram
_ALIASES: dict[str, str] = {
    "ema":  "ema_crossover",
    "macd": "macd_crossover",
}

_instances: dict[str, Strategy] = {}


def get_strategy(name: str) -> Strategy:
    """Return a shared (stateless) strategy instance by name or alias."""
    resolved = _ALIASES.get(name.lower(), name.lower())
    if resolved not in REGISTRY:
        raise ValueError(
            f"Unknown strategy '{name}'. "
            f"Available: {', '.join(REGISTRY)} (aliases: {', '.join(_ALIASES)})"
        )
    if resolved not in _instances:
        _instances[resolved] = REGISTRY[resolved]()
    return _instances[resolved]


def resolve_name(raw: str) -> str | None:
    """Return canonical strategy name for raw input, or None if not found."""
    low = raw.lower()
    if low in REGISTRY:
        return low
    if low in _ALIASES:
        return _ALIASES[low]
    # Prefix match
    matches = [k for k in REGISTRY if k.startswith(low)]
    return matches[0] if len(matches) == 1 else None


__all__ = ["Strategy", "REGISTRY", "get_strategy", "resolve_name",
           "EMACrossoverStrategy", "MACDCrossoverStrategy", "AIStrategy"]
