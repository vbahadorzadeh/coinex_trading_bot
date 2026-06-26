"""Per-user session management — persistent JSON store."""
import json
import threading
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta
from pathlib import Path

import config

USERS_FILE = Path(__file__).parent / "users.json"
SUB_DAYS   = 30


@dataclass
class UserRecord:
    chat_id:      int
    username:     str        = ""
    api_key:      str        = ""
    api_secret:   str        = ""
    sub_expiry:   str | None = None   # ISO-format UTC datetime; None = no active sub
    created_at:   str        = ""
    is_admin:     bool       = False
    symbols:      list       = field(default_factory=list)  # empty → use config.SYMBOLS
    dry_run:      bool       = False
    verified_txs: list       = field(default_factory=list)  # tx hashes already claimed

    # Per-user trading parameters (None = inherit global config default)
    leverage:         int   | None = None
    adx_min:          float | None = None
    atr_stop_mult:    float | None = None
    risk_per_trade:   float | None = None
    min_position_usd: float | None = None
    max_position_usd: float | None = None

    # ── Effective config (falls back to global if user hasn't set their own) ──

    @property
    def eff_leverage(self) -> int:
        return self.leverage if self.leverage is not None else config.LEVERAGE

    @property
    def eff_adx_min(self) -> float:
        return self.adx_min if self.adx_min is not None else config.ADX_TREND_MIN

    @property
    def eff_atr_stop_mult(self) -> float:
        return self.atr_stop_mult if self.atr_stop_mult is not None else config.ATR_STOP_MULT

    @property
    def eff_risk_per_trade(self) -> float:
        return self.risk_per_trade if self.risk_per_trade is not None else config.RISK_PER_TRADE

    @property
    def eff_min_position_usd(self) -> float:
        return self.min_position_usd if self.min_position_usd is not None else config.MIN_POSITION_USD

    @property
    def eff_max_position_usd(self) -> float:
        return self.max_position_usd if self.max_position_usd is not None else config.MAX_POSITION_USD

    def is_active(self) -> bool:
        if self.is_admin:
            return True
        if not self.sub_expiry:
            return False
        return datetime.fromisoformat(self.sub_expiry) > datetime.utcnow()

    def has_keys(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def days_remaining(self) -> int:
        if self.is_admin:
            return 9999
        if not self.sub_expiry:
            return 0
        return max(0, (datetime.fromisoformat(self.sub_expiry) - datetime.utcnow()).days)

    def effective_symbols(self) -> list[str]:
        return list(self.symbols) if self.symbols else list(config.SYMBOLS)


class UserDB:
    def __init__(self):
        self._lock  = threading.Lock()
        self._users: dict[int, UserRecord] = {}
        self._load()
        self._seed_admins()

    # ── Persistence ───────────────────────────────────────────────────────────

    def _load(self) -> None:
        if not USERS_FILE.exists():
            return
        try:
            with open(USERS_FILE) as f:
                for e in json.load(f):
                    u = UserRecord(**e)
                    self._users[u.chat_id] = u
        except Exception:
            pass

    def _save(self) -> None:
        with open(USERS_FILE, "w") as f:
            json.dump([asdict(u) for u in self._users.values()], f, indent=2)

    def _seed_admins(self) -> None:
        """Ensure all ADMIN_CHAT_IDS are in the DB with admin flag and default creds."""
        changed = False
        for cid in config.ADMIN_CHAT_IDS:
            if cid not in self._users:
                self._users[cid] = UserRecord(
                    chat_id=cid,
                    created_at=datetime.utcnow().isoformat(),
                    is_admin=True,
                    api_key=config.API_KEY,
                    api_secret=config.API_SECRET,
                )
                changed = True
            else:
                u = self._users[cid]
                if not u.is_admin:
                    u.is_admin = True
                    changed = True
                if not u.api_key:
                    u.api_key    = config.API_KEY
                    u.api_secret = config.API_SECRET
                    changed = True
        if changed:
            self._save()

    # ── CRUD ─────────────────────────────────────────────────────────────────

    def get(self, chat_id: int) -> UserRecord | None:
        return self._users.get(chat_id)

    def get_or_create(self, chat_id: int, username: str = "") -> UserRecord:
        with self._lock:
            if chat_id not in self._users:
                u = UserRecord(
                    chat_id=chat_id,
                    username=username,
                    created_at=datetime.utcnow().isoformat(),
                )
                self._users[chat_id] = u
                self._save()
            return self._users[chat_id]

    def update(self, user: UserRecord) -> None:
        with self._lock:
            self._users[user.chat_id] = user
            self._save()

    def remove(self, chat_id: int) -> bool:
        with self._lock:
            if chat_id in self._users:
                del self._users[chat_id]
                self._save()
                return True
            return False

    # ── Queries ───────────────────────────────────────────────────────────────

    def all_users(self) -> list[UserRecord]:
        return list(self._users.values())

    def all_active(self) -> list[UserRecord]:
        return [u for u in self._users.values() if u.is_active() and u.has_keys()]

    def all_tx_hashes(self) -> set[str]:
        return {tx.lower() for u in self._users.values() for tx in (u.verified_txs or [])}

    # ── Subscription ─────────────────────────────────────────────────────────

    def extend_subscription(self, chat_id: int, days: int = SUB_DAYS) -> UserRecord:
        with self._lock:
            u   = self._users[chat_id]
            now = datetime.utcnow()
            base = now
            if u.sub_expiry:
                existing = datetime.fromisoformat(u.sub_expiry)
                if existing > now:
                    base = existing
            u.sub_expiry = (base + timedelta(days=days)).isoformat()
            self._save()
            return u


db = UserDB()
