"""Atomic JSON state store + CSV trade journal for both engines."""
import csv
import json
import os
from datetime import datetime, timezone


class StateStore:
    def __init__(self, state_dir: str):
        os.makedirs(state_dir, exist_ok=True)
        self.state_path = os.path.join(state_dir, "positions.json")
        self.journal_path = os.path.join(state_dir, "trades.csv")
        self.state = self._load()

    def _load(self) -> dict:
        if os.path.exists(self.state_path):
            with open(self.state_path, "r", encoding="utf-8") as f:
                return json.load(f)
        return {
            "p2_positions": {},     # symbol -> pos dict
            "donch_positions": {},  # symbol -> pos dict
            "last_1h_bar": None,
            "last_1d_bar": None,
            "stats": {"p2_trades": 0, "p2_pnl": 0.0, "donch_trades": 0, "donch_pnl": 0.0},
        }

    def save(self):
        tmp = self.state_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(self.state, f, indent=2)
        os.replace(tmp, self.state_path)

    def log_trade(self, engine: str, trade: dict):
        exists = os.path.exists(self.journal_path)
        fields = [
            "timestamp_utc", "engine", "symbol", "side", "reason",
            "net_ret_pct", "pnl_usd", "r_mult", "hold_hours", "dry_run",
        ]
        row = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "engine": engine,
            "symbol": trade["symbol"],
            "side": trade["side"],
            "reason": trade["reason"],
            "net_ret_pct": round(trade["net_ret"] * 100.0, 4),
            "pnl_usd": round(trade["pnl_usd"], 4),
            "r_mult": round(trade["r_mult"], 4),
            "hold_hours": round(trade.get("hours_held", trade.get("days_held", 0.0) * 24.0), 2),
            "dry_run": trade.get("dry_run", True),
        }
        with open(self.journal_path, "a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=fields)
            if not exists:
                w.writeheader()
            w.writerow(row)

        if engine == "P2-LTF":
            self.state["stats"]["p2_trades"] += 1
            self.state["stats"]["p2_pnl"] = round(self.state["stats"]["p2_pnl"] + trade["pnl_usd"], 4)
        else:
            self.state["stats"]["donch_trades"] += 1
            self.state["stats"]["donch_pnl"] = round(self.state["stats"]["donch_pnl"] + trade["pnl_usd"], 4)
        self.save()
