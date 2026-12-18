"""
Telegram alert notifier with clear visual differentiation between:
  - [P2-LTF]    1H Beta-Hedged Relative-to-BTC Mean Reversion (⚡)
  - [DONCH-HTF] 24H Daily Donchian(20/10) Trend Following     (🏔️)
"""
import logging
import requests
from config import BotConfig

log = logging.getLogger("telegram")


def _fmt_px(px: float) -> str:
    if px >= 1000:
        return f"{px:,.2f}"
    if px >= 10:
        return f"{px:,.3f}"
    if px >= 0.1:
        return f"{px:.4f}"
    return f"{px:.6f}"


class TelegramNotifier:
    def __init__(self, cfg: BotConfig):
        self.token = cfg.tg_bot_token.strip()
        self.chat_id = cfg.tg_chat_id.strip()
        self.dry_run = cfg.dry_run
        self.enabled = bool(self.token and self.chat_id)

    def send(self, text: str) -> bool:
        if not self.enabled:
            log.info("[TELEGRAM DISABLED — CONSOLE MIRROR]\n%s", text)
            return False
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        payload = {
            "chat_id": self.chat_id,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        try:
            r = requests.post(url, json=payload, timeout=10)
            if r.status_code != 200:
                log.warning("Telegram send failed (%s): %s", r.status_code, r.text[:200])
                return False
            return True
        except Exception as e:
            log.warning("Telegram send error: %s", e)
            return False

    def _mode_tag(self) -> str:
        return "🧪 PAPER" if self.dry_run else "🔴 LIVE"

    # ------------------------------------------------------------------
    # Engine 1: [P2-LTF] Alerts (1H Beta-Hedged Relative Mean Reversion)
    # ------------------------------------------------------------------
    def alert_p2_open(self, pos: dict):
        dir_emoji = "🟢" if pos["side"] == "LONG" else "🔴"
        btc_side = "SHORT" if pos["side"] == "LONG" else "LONG"
        msg = (
            f"⚡ <b>[P2-LTF | 1H Mean-Rev] OPEN</b>  {self._mode_tag()}\n"
            f"{dir_emoji} <b>{pos['side']} {pos['symbol']}</b>  vs  <b>{btc_side} BTCUSDT</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Alt Leg:</b> <code>{pos['alt_qty']}</code> @ <code>${_fmt_px(pos['alt_entry'])}</code> (${pos['notional_usd']:.2f})\n"
            f"• <b>BTC Hedge (β={pos['beta']:.2f}):</b> <code>{pos['btc_qty']}</code> @ <code>${_fmt_px(pos['btc_entry'])}</code> (${pos['btc_notional_usd']:.2f})\n"
            f"• <b>Signal:</b> Z=<code>{pos['entry_z']:+.2f}</code> | Gap=<code>{pos['entry_gap']*100:.2f}%</code>\n"
            f"• <b>Spread Stop:</b> <code>-{pos['stop_pct']*100:.2f}%</code> (Risk ~${pos['risk_usd']:.2f})\n"
            f"• <b>Time Stop:</b> {pos['max_hold_hours']}h | Target: Revert to Rel-SMA(20)"
        )
        self.send(msg)

    def alert_p2_close(self, trade: dict):
        pnl = trade["pnl_usd"]
        res_emoji = "✅" if pnl > 0 else "❌"
        msg = (
            f"⚡ <b>[P2-LTF | 1H Mean-Rev] CLOSE</b>  {self._mode_tag()}\n"
            f"{res_emoji} <b>{trade['side']} {trade['symbol']} / BTC</b> — <i>{trade['reason']}</i>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Net PnL:</b> <code>${pnl:+.2f}</code> (<code>{trade['r_mult']:+.2f}R</code> | <code>{trade['net_ret']*100:+.2f}%</code>)\n"
            f"• <b>Alt:</b> <code>${_fmt_px(trade['alt_entry'])}</code> → <code>${_fmt_px(trade['alt_exit'])}</code>\n"
            f"• <b>BTC:</b> <code>${_fmt_px(trade['btc_entry'])}</code> → <code>${_fmt_px(trade['btc_exit'])}</code>\n"
            f"• <b>Held:</b> {trade['hours_held']:.1f}h"
        )
        self.send(msg)

    # ------------------------------------------------------------------
    # Engine 2: [DONCH-HTF] Alerts (24H Daily Donchian Trend Following)
    # ------------------------------------------------------------------
    def alert_donch_open(self, pos: dict):
        dir_emoji = "🟢" if pos["side"] == "LONG" else "🔴"
        msg = (
            f"🏔️ <b>[DONCH-HTF | 24H Trend] OPEN</b>  {self._mode_tag()}\n"
            f"{dir_emoji} <b>{pos['side']} {pos['symbol']}</b>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Qty:</b> <code>{pos['qty']}</code> @ <code>${_fmt_px(pos['entry_px'])}</code> (${pos['notional_usd']:.2f})\n"
            f"• <b>Hard Stop (3×ATR):</b> <code>${_fmt_px(pos['stop_px'])}</code> (Risk ~${pos['risk_usd']:.2f})\n"
            f"• <b>Breakout:</b> 20D Donchian | Exit: 10D Counter-Channel\n"
            f"• <b>BTC Regime:</b> {pos['btc_regime']}"
        )
        self.send(msg)

    def alert_donch_close(self, trade: dict):
        pnl = trade["pnl_usd"]
        res_emoji = "✅" if pnl > 0 else "❌"
        msg = (
            f"🏔️ <b>[DONCH-HTF | 24H Trend] CLOSE</b>  {self._mode_tag()}\n"
            f"{res_emoji} <b>{trade['side']} {trade['symbol']}</b> — <i>{trade['reason']}</i>\n"
            f"━━━━━━━━━━━━━━━━━━\n"
            f"• <b>Net PnL:</b> <code>${pnl:+.2f}</code> (<code>{trade['r_mult']:+.2f}R</code> | <code>{trade['net_ret']*100:+.2f}%</code>)\n"
            f"• <b>Price:</b> <code>${_fmt_px(trade['entry_px'])}</code> → <code>${_fmt_px(trade['exit_px'])}</code>\n"
            f"• <b>Held:</b> {trade['days_held']:.1f}d"
        )
        self.send(msg)

    # ------------------------------------------------------------------
    # System Alerts
    # ------------------------------------------------------------------
    def alert_startup(self, universe_n: int, p2_on: bool, donch_on: bool):
        engines = []
        if p2_on:
            engines.append("⚡ P2-LTF (1H)")
        if donch_on:
            engines.append("🏔️ DONCH-HTF (24H)")
        msg = (
            f"🤖 <b>WEEX Dual-Engine Bot Started</b>  {self._mode_tag()}\n"
            f"• <b>Engines:</b> {', '.join(engines) or 'None'}\n"
            f"• <b>Universe:</b> Top {universe_n} WEEX USDT Perps"
        )
        self.send(msg)

    def alert_error(self, context: str, err: str):
        self.send(f"⚠️ <b>WEEX Bot Error ({context})</b>\n<code>{err[:400]}</code>")
