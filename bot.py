"""
WEEX Dual-Engine Trading Bot
  - Engine 1 [P2-LTF]:    1H Beta-Hedged Relative-to-BTC Mean Reversion
  - Engine 2 [DONCH-HTF]: 24H Daily Donchian(20/10) Trend Following
Runs cleanly as a systemd service on a DigitalOcean droplet.
"""
import argparse
import logging
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from config import BotConfig
from state_store import StateStore
from strategies import evaluate_p2_ltf, evaluate_donch_htf
from telegram_alerts import TelegramNotifier
from weex_client import WeexClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("bot")


class DualEngineBot:
    def __init__(self, cfg: BotConfig):
        self.cfg = cfg
        self.client = WeexClient(cfg)
        self.tg = TelegramNotifier(cfg)
        self.store = StateStore(cfg.state_dir)
        self.universe: list[str] = []
        self.last_universe_refresh = 0.0
        self.started_ts = time.time()
        self.last_top_z_str = ""

    def refresh_universe(self):
        now = time.time()
        if not self.universe or (now - self.last_universe_refresh) >= self.cfg.universe_refresh_hours * 3600:
            self.client.load_exchange_info()
            self.universe = self.client.get_top_liquid_symbols(self.cfg.universe_size)
            self.last_universe_refresh = now
            log.info("Universe refreshed: %d WEEX symbols (top 5: %s)", len(self.universe), self.universe[:5])

    def _fetch_all_klines(self, interval: str, limit: int) -> dict:
        out = {}
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(self.client.get_klines, sym, interval, limit): sym for sym in self.universe}
            for fut in as_completed(futs):
                sym = futs[fut]
                df = fut.result()
                if df is not None:
                    out[sym] = df
        return out

    # ------------------------------------------------------------------
    # Execution Helpers: [P2-LTF]
    # ------------------------------------------------------------------
    def _open_p2(self, cand: dict):
        sym = cand["symbol"]
        side = cand["side"]
        beta = cand["beta"]
        stop_pct = cand["stop_pct"]

        notional = min(self.cfg.p2_risk_usd / stop_pct, self.cfg.p2_max_notional_usd)
        btc_notional = notional * beta

        alt_book = self.client.get_book_ticker(sym)
        btc_book = self.client.get_book_ticker("BTCUSDT")
        if not alt_book or not btc_book:
            return

        alt_qty = notional / alt_book["mid"]
        btc_qty = btc_notional / btc_book["mid"]

        alt_order_side = "BUY" if side == "LONG" else "SELL"
        btc_order_side = "SELL" if side == "LONG" else "BUY"
        otype = "LIMIT" if self.cfg.p2_use_maker_limit else "MARKET"

        r_alt = self.client.place_order(sym, alt_order_side, alt_qty, order_type=otype, post_only=(otype == "LIMIT"))
        if not r_alt.get("ok"):
            log.warning("[P2-LTF] Failed opening alt leg %s: %s", sym, r_alt.get("error"))
            return

        r_btc = self.client.place_order("BTCUSDT", btc_order_side, btc_qty, order_type=otype, post_only=(otype == "LIMIT"))
        if not r_btc.get("ok"):
            # Unwind alt leg immediately if BTC hedge fails
            log.error("[P2-LTF] BTC hedge failed for %s — unwinding alt leg!", sym)
            unwind_side = "SELL" if alt_order_side == "BUY" else "BUY"
            self.client.place_order(sym, unwind_side, r_alt["qty"], order_type="MARKET", reduce_only=True)
            self.tg.alert_error("P2-LTF Hedge Fail", f"{sym} BTC hedge failed; alt leg unwound: {r_btc.get('error')}")
            return

        actual_alt_notional = r_alt["qty"] * r_alt["fill_price"]
        actual_btc_notional = r_btc["qty"] * r_btc["fill_price"]
        pos = {
            "symbol": sym,
            "side": side,
            "opened_ts": time.time(),
            "alt_qty": r_alt["qty"],
            "alt_entry": r_alt["fill_price"],
            "btc_qty": r_btc["qty"],
            "btc_entry": r_btc["fill_price"],
            "beta": beta,
            "stop_pct": stop_pct,
            "notional_usd": actual_alt_notional,
            "btc_notional_usd": actual_btc_notional,
            "risk_usd": actual_alt_notional * stop_pct,
            "entry_z": cand["z"],
            "entry_gap": cand["gap"],
            "max_hold_hours": self.cfg.p2_max_hold_hours,
        }
        self.store.state["p2_positions"][sym] = pos
        self.store.save()
        log.info("[P2-LTF] OPEN %s %s (β=%.2f, $%.2f)", side, sym, beta, actual_alt_notional)
        self.tg.alert_p2_open(pos)

    def _close_p2(self, sym: str, reason: str):
        pos = self.store.state["p2_positions"].get(sym)
        if not pos:
            return
        alt_close_side = "SELL" if pos["side"] == "LONG" else "BUY"
        btc_close_side = "BUY" if pos["side"] == "LONG" else "SELL"
        otype = "LIMIT" if (reason == "mean_reversion_tp" and self.cfg.p2_use_maker_limit) else "MARKET"

        r_alt = self.client.place_order(sym, alt_close_side, pos["alt_qty"], order_type=otype, reduce_only=True)
        r_btc = self.client.place_order("BTCUSDT", btc_close_side, pos["btc_qty"], order_type=otype, reduce_only=True)
        if not r_alt.get("ok") or not r_btc.get("ok"):
            self.tg.alert_error("P2-LTF Close", f"{sym} close error: alt={r_alt.get('error')} btc={r_btc.get('error')}")
            return

        sign = 1.0 if pos["side"] == "LONG" else -1.0
        alt_ret = (r_alt["fill_price"] - pos["alt_entry"]) / pos["alt_entry"]
        btc_ret = (r_btc["fill_price"] - pos["btc_entry"]) / pos["btc_entry"]
        gross_ret = sign * (alt_ret - pos["beta"] * btc_ret)
        fee_rate = (0.0004 if otype == "LIMIT" else 0.0014) * (1.0 + pos["beta"])
        net_ret = gross_ret - fee_rate
        pnl_usd = pos["notional_usd"] * net_ret
        r_mult = pnl_usd / pos["risk_usd"] if pos["risk_usd"] > 0 else 0.0
        hours_held = (time.time() - pos["opened_ts"]) / 3600.0

        trade = {
            "symbol": sym,
            "side": pos["side"],
            "reason": reason,
            "alt_entry": pos["alt_entry"],
            "alt_exit": r_alt["fill_price"],
            "btc_entry": pos["btc_entry"],
            "btc_exit": r_btc["fill_price"],
            "net_ret": net_ret,
            "pnl_usd": pnl_usd,
            "r_mult": r_mult,
            "hours_held": hours_held,
            "dry_run": self.cfg.dry_run,
        }
        del self.store.state["p2_positions"][sym]
        self.store.log_trade("P2-LTF", trade)
        log.info("[P2-LTF] CLOSE %s %s (%s): $%+.2f (%+.2fR)", pos["side"], sym, reason, pnl_usd, r_mult)
        self.tg.alert_p2_close(trade)

    # ------------------------------------------------------------------
    # Execution Helpers: [DONCH-HTF]
    # ------------------------------------------------------------------
    def _open_donch(self, cand: dict):
        sym = cand["symbol"]
        side = cand["side"]
        stop_pct = cand["stop_pct"]
        notional = min(self.cfg.donch_risk_usd / stop_pct, self.cfg.donch_max_notional_usd)

        book = self.client.get_book_ticker(sym)
        if not book:
            return
        qty = notional / book["mid"]
        order_side = "BUY" if side == "LONG" else "SELL"
        res = self.client.place_order(sym, order_side, qty, order_type="MARKET")
        if not res.get("ok"):
            log.warning("[DONCH-HTF] Failed opening %s: %s", sym, res.get("error"))
            return

        ep = res["fill_price"]
        stop_px = ep - cand["stop_dist"] if side == "LONG" else ep + cand["stop_dist"]
        actual_notional = res["qty"] * ep
        pos = {
            "symbol": sym,
            "side": side,
            "opened_ts": time.time(),
            "qty": res["qty"],
            "entry_px": ep,
            "stop_px": self.client.round_price(sym, stop_px),
            "notional_usd": actual_notional,
            "risk_usd": actual_notional * stop_pct,
            "btc_regime": cand["btc_regime"],
        }
        self.store.state["donch_positions"][sym] = pos
        self.store.save()
        log.info("[DONCH-HTF] OPEN %s %s @ %s ($%.2f)", side, sym, ep, actual_notional)
        self.tg.alert_donch_open(pos)

    def _close_donch(self, sym: str, reason: str):
        pos = self.store.state["donch_positions"].get(sym)
        if not pos:
            return
        close_side = "SELL" if pos["side"] == "LONG" else "BUY"
        res = self.client.place_order(sym, close_side, pos["qty"], order_type="MARKET", reduce_only=True)
        if not res.get("ok"):
            self.tg.alert_error("DONCH-HTF Close", f"{sym} close error: {res.get('error')}")
            return

        sign = 1.0 if pos["side"] == "LONG" else -1.0
        gross_ret = sign * (res["fill_price"] - pos["entry_px"]) / pos["entry_px"]
        net_ret = gross_ret - 0.0024  # realistic WEEX taker round-trip
        pnl_usd = pos["notional_usd"] * net_ret
        r_mult = pnl_usd / pos["risk_usd"] if pos["risk_usd"] > 0 else 0.0
        days_held = (time.time() - pos["opened_ts"]) / 86400.0

        trade = {
            "symbol": sym,
            "side": pos["side"],
            "reason": reason,
            "entry_px": pos["entry_px"],
            "exit_px": res["fill_price"],
            "net_ret": net_ret,
            "pnl_usd": pnl_usd,
            "r_mult": r_mult,
            "days_held": days_held,
            "dry_run": self.cfg.dry_run,
        }
        del self.store.state["donch_positions"][sym]
        self.store.log_trade("DONCH-HTF", trade)
        log.info("[DONCH-HTF] CLOSE %s %s (%s): $%+.2f (%+.2fR)", pos["side"], sym, reason, pnl_usd, r_mult)
        self.tg.alert_donch_close(trade)

    # ------------------------------------------------------------------
    # Scheduled Cycles
    # ------------------------------------------------------------------
    def check_intraday_stops(self):
        # 1) Check [P2-LTF] hard spread stops & time stops
        p2_pos = self.store.state["p2_positions"]
        if p2_pos:
            btc_book = self.client.get_book_ticker("BTCUSDT")
            if btc_book:
                for sym in list(p2_pos.keys()):
                    pos = p2_pos[sym]
                    hours_held = (time.time() - pos["opened_ts"]) / 3600.0
                    if hours_held >= pos["max_hold_hours"]:
                        self._close_p2(sym, "time_stop")
                        continue
                    alt_book = self.client.get_book_ticker(sym)
                    if not alt_book:
                        continue
                    sign = 1.0 if pos["side"] == "LONG" else -1.0
                    alt_ret = (alt_book["mid"] - pos["alt_entry"]) / pos["alt_entry"]
                    btc_ret = (btc_book["mid"] - pos["btc_entry"]) / pos["btc_entry"]
                    spread_ret = sign * (alt_ret - pos["beta"] * btc_ret)
                    if spread_ret <= -pos["stop_pct"]:
                        self._close_p2(sym, "hard_spread_stop")

        # 2) Check [DONCH-HTF] hard 3xATR stops
        donch_pos = self.store.state["donch_positions"]
        for sym in list(donch_pos.keys()):
            pos = donch_pos[sym]
            book = self.client.get_book_ticker(sym)
            if not book:
                continue
            if (pos["side"] == "LONG" and book["mid"] <= pos["stop_px"]) or (
                pos["side"] == "SHORT" and book["mid"] >= pos["stop_px"]
            ):
                self._close_donch(sym, "atr_hard_stop")

    def run_1h_p2_cycle(self):
        if not self.cfg.enable_p2:
            return
        log.info("--- Running [P2-LTF] 1H Cycle ---")
        klines_1h = self._fetch_all_klines("1h", limit=200)
        exits, entries, top_z = evaluate_p2_ltf(klines_1h, self.store.state["p2_positions"], self.cfg)
        self.last_top_z_str = ", ".join(f"{s.replace('USDT','')}:{z:+.2f}({g*100:.1f}%)" for s, z, g in top_z)
        for sym, reason in exits:
            self._close_p2(sym, reason)

        slots = self.cfg.p2_max_positions - len(self.store.state["p2_positions"])
        for cand in entries[: max(0, slots)]:
            self._open_p2(cand)
        log.info(
            "[P2-LTF] Cycle done | Exits: %d | Candidates: %d | Open: %d | Top |Z|: %s",
            len(exits), len(entries), len(self.store.state["p2_positions"]), self.last_top_z_str,
        )

    def run_24h_donch_cycle(self):
        if not self.cfg.enable_donch:
            return
        log.info("--- Running [DONCH-HTF] 24H Cycle ---")
        klines_1d = self._fetch_all_klines("1d", limit=90)
        exits, entries, regime = evaluate_donch_htf(klines_1d, self.store.state["donch_positions"], self.cfg)
        for sym, reason in exits:
            self._close_donch(sym, reason)

        slots = self.cfg.donch_max_positions - len(self.store.state["donch_positions"])
        for cand in entries[: max(0, slots)]:
            self._open_donch(cand)
        log.info("[DONCH-HTF] Cycle done (%s) | Exits: %d | Candidates: %d | Open: %d", regime, len(exits), len(entries), len(self.store.state["donch_positions"]))

    def send_status_report(self):
        p2_lines = []
        p2_pos = self.store.state["p2_positions"]
        btc_book = self.client.get_book_ticker("BTCUSDT") if p2_pos else None
        for sym, pos in p2_pos.items():
            hrs = (time.time() - pos["opened_ts"]) / 3600.0
            upnl_str = ""
            alt_book = self.client.get_book_ticker(sym)
            if alt_book and btc_book:
                sign = 1.0 if pos["side"] == "LONG" else -1.0
                alt_ret = (alt_book["mid"] - pos["alt_entry"]) / pos["alt_entry"]
                btc_ret = (btc_book["mid"] - pos["btc_entry"]) / pos["btc_entry"]
                sp_ret = sign * (alt_ret - pos["beta"] * btc_ret)
                upnl = pos["notional_usd"] * sp_ret
                upnl_str = f" | uPnL <code>${upnl:+.2f}</code> ({sp_ret*100:+.2f}%)"
            p2_lines.append(f"• {pos['side']} <b>{sym}</b> ({hrs:.1f}h/{pos['max_hold_hours']}h){upnl_str}")

        donch_lines = []
        for sym, pos in self.store.state["donch_positions"].items():
            days = (time.time() - pos["opened_ts"]) / 86400.0
            upnl_str = ""
            book = self.client.get_book_ticker(sym)
            if book:
                sign = 1.0 if pos["side"] == "LONG" else -1.0
                ret = sign * (book["mid"] - pos["entry_px"]) / pos["entry_px"]
                upnl = pos["notional_usd"] * ret
                upnl_str = f" | uPnL <code>${upnl:+.2f}</code> ({ret*100:+.2f}%)"
            donch_lines.append(f"• {pos['side']} <b>{sym}</b> ({days:.1f}d){upnl_str}")

        self.tg.alert_status(
            uptime_hrs=(time.time() - self.started_ts) / 3600.0,
            universe_n=len(self.universe),
            last_1h=self.store.state.get("last_1h_bar") or "—",
            last_1d=self.store.state.get("last_1d_bar") or "—",
            p2_lines=p2_lines,
            donch_lines=donch_lines,
            stats=self.store.state.get("stats", {}),
            top_z_str=self.last_top_z_str,
        )

    def run_forever(self):
        self.refresh_universe()
        self.tg.alert_startup(len(self.universe), self.cfg.enable_p2, self.cfg.enable_donch)
        # Drain any old pending Telegram updates on startup
        self.tg.poll_commands()
        last_stop_check = 0.0

        while True:
            try:
                now = datetime.now(timezone.utc)
                hour_key = now.strftime("%Y-%m-%dT%H")
                day_key = now.strftime("%Y-%m-%d")

                # Respond to /status from your phone
                cmds = self.tg.poll_commands()
                if "/status" in cmds:
                    self.send_status_report()

                # Refresh universe once a day
                self.refresh_universe()

                # 1H P2-LTF trigger (15s after the hour)
                if self.store.state.get("last_1h_bar") != hour_key and now.second >= 15:
                    self.run_1h_p2_cycle()
                    self.store.state["last_1h_bar"] = hour_key
                    self.store.save()

                # 24H DONCH-HTF trigger (30s after 00:00 UTC)
                if self.store.state.get("last_1d_bar") != day_key and now.hour == 0 and now.second >= 30:
                    self.run_24h_donch_cycle()
                    self.store.state["last_1d_bar"] = day_key
                    self.store.save()

                # Intraday stop monitor every N seconds
                if time.time() - last_stop_check >= self.cfg.stop_check_interval_sec:
                    self.check_intraday_stops()
                    last_stop_check = time.time()

            except Exception as e:
                log.exception("Main loop error: %s", e)
                self.tg.alert_error("Main Loop", str(e))
            time.sleep(10)


def send_sample_telegram_alerts(tg: TelegramNotifier):
    tg.alert_p2_open({
        "symbol": "SUIUSDT", "side": "LONG", "alt_qty": 120.0, "alt_entry": 0.552,
        "btc_qty": 0.0018, "btc_entry": 45800.0, "beta": 1.25, "notional_usd": 66.24,
        "btc_notional_usd": 82.80, "entry_z": -3.42, "entry_gap": 0.0285,
        "stop_pct": 0.075, "risk_usd": 5.0, "max_hold_hours": 18,
    })
    tg.alert_p2_close({
        "symbol": "SUIUSDT", "side": "LONG", "reason": "mean_reversion_tp",
        "alt_entry": 0.552, "alt_exit": 0.571, "btc_entry": 45800.0, "btc_exit": 45950.0,
        "net_ret": 0.029, "pnl_usd": 1.92, "r_mult": 0.38, "hours_held": 6.5,
    })
    tg.alert_donch_open({
        "symbol": "ZECUSDT", "side": "LONG", "qty": 0.22, "entry_px": 635.0,
        "stop_px": 540.0, "notional_usd": 139.70, "risk_usd": 10.0,
        "btc_regime": "BULL (BTC > 50D EMA)",
    })
    tg.alert_donch_close({
        "symbol": "ZECUSDT", "side": "LONG", "reason": "10D_donch_exit",
        "entry_px": 635.0, "exit_px": 790.0, "net_ret": 0.241, "pnl_usd": 33.75,
        "r_mult": 3.38, "days_held": 14.2,
    })


def main():
    parser = argparse.ArgumentParser(description="WEEX Dual-Engine Trading Bot")
    parser.add_argument("--once", action="store_true", help="Run one 1H + 24H + stop-check pass and exit")
    parser.add_argument("--test-telegram", action="store_true", help="Send sample [P2-LTF] and [DONCH-HTF] alerts")
    parser.add_argument("--test-weex-auth", action="store_true", help="Verify WEEX API credentials & IP whitelist")
    args = parser.parse_args()

    cfg = BotConfig()
    bot = DualEngineBot(cfg)

    if args.test_weex_auth:
        res = bot.client.test_auth()
        if res.get("ok"):
            print("WEEX AUTH OK via", res["endpoint"])
            print("Balance response:", str(res["data"])[:400])
        else:
            print("WEEX AUTH FAILED:", res.get("error"))
        return

    if args.test_telegram:
        send_sample_telegram_alerts(bot.tg)
        return

    if args.once:
        bot.refresh_universe()
        bot.check_intraday_stops()
        bot.run_1h_p2_cycle()
        bot.run_24h_donch_cycle()
        return

    bot.run_forever()


if __name__ == "__main__":
    main()
