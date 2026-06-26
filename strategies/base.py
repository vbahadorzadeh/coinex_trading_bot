from abc import ABC, abstractmethod
import pandas as pd


class Strategy(ABC):
    name: str = "unnamed"
    description: str = ""

    @abstractmethod
    def build_dataframe(self, candles: list[dict]) -> pd.DataFrame:
        """Append indicator columns to a DataFrame of candles."""

    @abstractmethod
    def get_signal(self, df: pd.DataFrame) -> str:
        """Return 'long', 'short', or 'flat'. Only fire on crossovers, not continuation."""

    @abstractmethod
    def get_stop_price(self, df: pd.DataFrame, signal: str,
                       atr_mult: float = None) -> float:
        """Return the initial stop-loss price for the given signal."""

    def is_trending(self, df: pd.DataFrame, adx_min: float = None) -> bool:
        """Return True if market regime allows a new entry. Default: always True."""
        return True

    def __repr__(self) -> str:
        return f"{self.__class__.__name__}(name={self.name!r})"
