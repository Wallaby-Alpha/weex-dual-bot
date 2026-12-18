"""
WEEX Futures v3 REST client.
- Public market data: exchangeInfo, 24h tickers, klines, bookTicker.
- Private signed orders: HMAC-SHA256 Base64 (ACCESS-KEY, ACCESS-SIGN, ACCESS-TIMESTAMP, ACCESS-PASSPHRASE).
- Automatic DRY_RUN simulation using live WEEX bookTicker prices.
"""
import base64
import hashlib
import hmac
import json
import math
import time
import logging
from typing import Optional
import requests
import pandas as pd

from config import BotConfig

log = logging.getLogger("weex_client")

STABLE_BASES = {
    "USDC", "FDUSD", "TUSD", "USDP", "DAI", "BUSD", "USDE", "EUR",
    "AEUR", "USTC", "USD1", "RLUSD", "PYUSD", "USDD", "BFUSD", "PAXG",
}


class WeexClient:
    def __init__(self, cfg: BotConfig):
        self.cfg = cfg
        self.base = cfg.weex_base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "WeexDualBot/1.0"})
        self.contracts: dict[str, dict] = {}

    # ------------------------------------------------------------------
    # Public Market Data
    # ------------------------------------------------------------------
    def load_exchange_info(self) -> dict[str, dict]:
        r = self.session.get(f"{self.base}/capi/v3/market/exchangeInfo", timeout=20)
        r.raise_for_status()
        data = r.json()
        out = {}
        for s in data.get("symbols", []):
            if s.get("quoteAsset") != "USDT" or s.get("contractType") != "PERPETUAL":
                continue
            if s.get("baseAsset", "") in STABLE_BASES:
                continue
            out[s["symbol"]] = {
                "symbol": s["symbol"],
                "base": s.get("baseAsset", ""),
                "pricePrecision": int(s.get("pricePrecision", 4)),
                "quantityPrecision": int(s.get("quantityPrecision", 3)),
                "minOrderSize": float(s.get("minOrderSize", 0.001)),
                "makerFee": float(s.get("makerFeeRate", 0.0002)),
                "takerFee": float(s.get("takerFeeRate", 0.0008)),
            }
        self.contracts = out
        return out

    def get_top_liquid_symbols(self, top_n: int = 50) -> list[str]:
        if not self.contracts:
            self.load_exchange_info()
        r = self.session.get(f"{self.base}/capi/v3/market/ticker/24hr", timeout=20)
        r.raise_for_status()
        tickers = r.json()
        ranked = []
        for t in tickers:
            sym = t.get("symbol", "")
            if sym in self.contracts:
                try:
                    qvol = float(t.get("quoteVolume", 0) or 0)
                except ValueError:
                    qvol = 0.0
                ranked.append((sym, qvol))
        ranked.sort(key=lambda x: x[1], reverse=True)
        selected = [s for s, _ in ranked[:top_n]]
        if "BTCUSDT" not in selected and "BTCUSDT" in self.contracts:
            selected = ["BTCUSDT"] + selected[:-1]
        return selected

    def get_klines(self, symbol: str, interval: str = "1h", limit: int = 220) -> Optional[pd.DataFrame]:
        """Fetch recent OHLCV candles from WEEX v3. Returns completed candles (drops current open bar)."""
        params = {"symbol": symbol, "interval": interval, "limit": limit}
        try:
            r = self.session.get(f"{self.base}/capi/v3/market/klines", params=params, timeout=15)
            if r.status_code != 200:
                return None
            rows = r.json()
            if not isinstance(rows, list) or len(rows) < 25:
                return None
            df = pd.DataFrame(
                rows,
                columns=[
                    "open_time", "open", "high", "low", "close", "volume",
                    "close_time", "quote_vol", "trades", "taker_base", "taker_quote",
                ][: len(rows[0])],
            )
            df["timestamp"] = pd.to_datetime(df["open_time"].astype(int), unit="ms", utc=True)
            df = df.drop_duplicates(subset=["timestamp"]).set_index("timestamp").sort_index()
            for c in ["open", "high", "low", "close", "volume"]:
                df[c] = df[c].astype(float)
            # Drop the currently forming bar so we only evaluate closed candles
            now_ms = int(time.time() * 1000)
            if "close_time" in df.columns and int(df["close_time"].iloc[-1]) > now_ms:
                df = df.iloc[:-1]
            return df[["open", "high", "low", "close", "volume"]]
        except Exception as e:
            log.warning("get_klines(%s, %s) failed: %s", symbol, interval, e)
            return None

    def get_book_ticker(self, symbol: str) -> Optional[dict]:
        try:
            r = self.session.get(
                f"{self.base}/capi/v3/market/ticker/bookTicker",
                params={"symbol": symbol},
                timeout=10,
            )
            r.raise_for_status()
            data = r.json()
            item = data[0] if isinstance(data, list) and data else data
            return {
                "bid": float(item["bidPrice"]),
                "ask": float(item["askPrice"]),
                "mid": (float(item["bidPrice"]) + float(item["askPrice"])) / 2.0,
            }
        except Exception as e:
            log.warning("get_book_ticker(%s) failed: %s", symbol, e)
            return None

    # ------------------------------------------------------------------
    # Precision & Signing Helpers
    # ------------------------------------------------------------------
    def round_qty(self, symbol: str, qty: float) -> float:
        meta = self.contracts.get(symbol, {})
        prec = meta.get("quantityPrecision", 3)
        min_sz = meta.get("minOrderSize", 0.001)
        factor = 10 ** prec
        rounded = math.floor(qty * factor) / factor
        return rounded if rounded >= min_sz else 0.0

    def round_price(self, symbol: str, price: float) -> float:
        meta = self.contracts.get(symbol, {})
        prec = meta.get("pricePrecision", 4)
        return round(price, prec)

    def _sign(self, timestamp: str, method: str, path: str, body_str: str = "") -> str:
        msg = f"{timestamp}{method.upper()}{path}{body_str}"
        mac = hmac.new(
            self.cfg.weex_secret_key.encode("utf-8"),
            msg.encode("utf-8"),
            hashlib.sha256,
        )
        return base64.b64encode(mac.digest()).decode("utf-8")

    def _private_post(self, path: str, payload: dict) -> dict:
        ts = str(int(time.time() * 1000))
        body_str = json.dumps(payload, separators=(",", ":"))
        sig = self._sign(ts, "POST", path, body_str)
        headers = {
            "ACCESS-KEY": self.cfg.weex_api_key,
            "ACCESS-SIGN": sig,
            "ACCESS-PASSPHRASE": self.cfg.weex_passphrase,
            "ACCESS-TIMESTAMP": ts,
            "Content-Type": "application/json",
        }
        r = self.session.post(f"{self.base}{path}", headers=headers, data=body_str, timeout=15)
        r.raise_for_status()
        return r.json()

    # ------------------------------------------------------------------
    # Order Execution (Live or Dry-Run)
    # ------------------------------------------------------------------
    def place_order(
        self,
        symbol: str,
        side: str,               # "BUY" or "SELL"
        qty: float,
        order_type: str = "MARKET",  # "MARKET" or "LIMIT"
        reduce_only: bool = False,
        post_only: bool = False,
    ) -> dict:
        """
        Execute an order on WEEX (or simulate cleanly when DRY_RUN=True).
        Returns {"ok": bool, "fill_price": float, "qty": float, "order_id": str, "dry_run": bool, "raw": dict}.
        """
        qty = self.round_qty(symbol, qty)
        if qty <= 0:
            return {"ok": False, "error": f"qty below minOrderSize for {symbol}", "qty": 0.0}

        book = self.get_book_ticker(symbol)
        if not book:
            return {"ok": False, "error": f"no bookTicker for {symbol}", "qty": qty}

        # Pick passive BBO for post-only limit, or crossing BBO for market
        if order_type == "LIMIT":
            px = book["bid"] if side == "BUY" else book["ask"]
        else:
            px = book["ask"] if side == "BUY" else book["bid"]
        px = self.round_price(symbol, px)

        if self.cfg.dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "order_id": f"DRY-{int(time.time() * 1000)}",
                "symbol": symbol,
                "side": side,
                "qty": qty,
                "fill_price": px,
                "order_type": order_type,
            }

        payload = {
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "quantity": str(qty),
            "reduceOnly": reduce_only,
        }
        if order_type == "LIMIT":
            payload["price"] = str(px)
            payload["timeInForce"] = "GTX" if post_only else "GTC"

        try:
            resp = self._private_post(self.cfg.weex_order_path, payload)
            return {
                "ok": True,
                "dry_run": False,
                "order_id": str(resp.get("orderId", resp.get("data", {}).get("orderId", "unknown"))),
                "symbol": symbol,
                "side": side,
                "qty": qty,
                "fill_price": px,
                "order_type": order_type,
                "raw": resp,
            }
        except Exception as e:
            log.error("WEEX place_order failed (%s %s %s): %s", symbol, side, qty, e)
            return {"ok": False, "dry_run": False, "error": str(e), "qty": qty}
