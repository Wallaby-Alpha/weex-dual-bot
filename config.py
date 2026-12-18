"""Configuration loader for WEEX Dual-Engine Bot (P2-LTF + DONCH-HTF)."""
import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _bool(key: str, default: bool) -> bool:
    v = os.getenv(key)
    if v is None:
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


@dataclass
class BotConfig:
    # Mode
    dry_run: bool = _bool("DRY_RUN", True)

    # WEEX API
    weex_api_key: str = os.getenv("WEEX_API_KEY", "")
    weex_secret_key: str = os.getenv("WEEX_SECRET_KEY", "")
    weex_passphrase: str = os.getenv("WEEX_PASSPHRASE", "")
    weex_base_url: str = os.getenv("WEEX_BASE_URL", "https://api-contract.weex.com")
    weex_order_path: str = os.getenv("WEEX_ORDER_PATH", "/capi/v3/order")

    # Telegram
    tg_bot_token: str = os.getenv("TELEGRAM_BOT_TOKEN", "")
    tg_chat_id: str = os.getenv("TELEGRAM_CHAT_ID", "")

    # Universe
    universe_size: int = int(os.getenv("UNIVERSE_SIZE", "50"))
    universe_refresh_hours: int = int(os.getenv("UNIVERSE_REFRESH_HOURS", "24"))

    # Engine 1: [P2-LTF] 1H Beta-Hedged Relative-to-BTC Mean Reversion
    enable_p2: bool = _bool("ENABLE_P2_LTF", True)
    p2_z_thresh: float = float(os.getenv("P2_Z_THRESH", "3.25"))
    p2_min_gap: float = float(os.getenv("P2_MIN_GAP", "0.020"))
    p2_atr_stop: float = float(os.getenv("P2_ATR_STOP", "3.0"))
    p2_max_hold_hours: int = int(os.getenv("P2_MAX_HOLD_HOURS", "18"))
    p2_max_positions: int = int(os.getenv("P2_MAX_POSITIONS", "4"))
    p2_risk_usd: float = float(os.getenv("P2_RISK_USD", "5.0"))        # De minimis default ($5 risk/trade)
    p2_max_notional_usd: float = float(os.getenv("P2_MAX_NOTIONAL_USD", "100.0"))
    p2_use_maker_limit: bool = _bool("P2_USE_MAKER_LIMIT", True)
    p2_maker_wait_sec: int = int(os.getenv("P2_MAKER_WAIT_SEC", "20"))

    # Engine 2: [DONCH-HTF] 24H Daily Donchian(20/10) Trend Following
    enable_donch: bool = _bool("ENABLE_DONCH_HTF", True)
    donch_entry_days: int = int(os.getenv("DONCH_ENTRY_DAYS", "20"))
    donch_exit_days: int = int(os.getenv("DONCH_EXIT_DAYS", "10"))
    donch_atr_stop: float = float(os.getenv("DONCH_ATR_STOP", "3.0"))
    donch_btc_ema_days: int = int(os.getenv("DONCH_BTC_EMA_DAYS", "50"))
    donch_allow_short: bool = _bool("DONCH_ALLOW_SHORT", True)
    donch_max_positions: int = int(os.getenv("DONCH_MAX_POSITIONS", "6"))
    donch_risk_usd: float = float(os.getenv("DONCH_RISK_USD", "10.0"))  # De minimis default ($10 risk/trade)
    donch_max_notional_usd: float = float(os.getenv("DONCH_MAX_NOTIONAL_USD", "150.0"))

    # Runtime
    stop_check_interval_sec: int = int(os.getenv("STOP_CHECK_INTERVAL_SEC", "300"))
    state_dir: str = os.getenv("STATE_DIR", os.path.join(os.path.dirname(__file__), "state"))
