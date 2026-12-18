"""Pure signal & indicator logic for Engine 1 (P2-LTF) and Engine 2 (DONCH-HTF)."""
import numpy as np
import pandas as pd
from config import BotConfig


def calc_atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    prev_c = c.shift(1)
    tr = pd.concat([(h - l), (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / n, min_periods=n, adjust=False).mean()


def evaluate_p2_ltf(
    klines_1h: dict[str, pd.DataFrame],
    open_positions: dict[str, dict],
    cfg: BotConfig,
) -> tuple[list[tuple[str, str]], list[dict], list[tuple[str, float, float]]]:
    """
    Evaluate 1H Beta-Hedged Relative-to-BTC Mean Reversion on latest completed 1H bar.
    Returns:
      - exits: list of (symbol, reason)
      - entries: ranked list of candidate dicts
      - top_z: top 3 closest (symbol, z, gap) for monitoring visibility
    """
    btc = klines_1h.get("BTCUSDT")
    if btc is None or len(btc) < 180:
        return [], [], []

    btc_c = btc["close"]
    btc_ret = btc_c.pct_change()
    btc_var = btc_ret.rolling(168).var().replace(0, np.nan)

    exits = []
    entries = []
    all_z = []

    for sym, df in klines_1h.items():
        if sym == "BTCUSDT" or len(df) < 180:
            continue
        aligned_c = df["close"].reindex(btc.index).ffill()
        rel = aligned_c / btc_c
        rel_sma = rel.rolling(20).mean()
        rel_std = rel.rolling(20).std(ddof=0).replace(0, np.nan)
        rel_z = (rel - rel_sma) / rel_std
        rel_gap = (rel - rel_sma).abs() / rel

        last_rel = float(rel.iloc[-1])
        last_sma = float(rel_sma.iloc[-1])
        last_z = float(rel_z.iloc[-1])
        last_gap = float(rel_gap.iloc[-1])

        if np.isnan(last_z) or np.isnan(last_sma) or np.isnan(last_gap):
            continue
        all_z.append((sym, last_z, last_gap))

        # Check mean-reversion exit for open positions
        if sym in open_positions:
            pos = open_positions[sym]
            if pos["side"] == "LONG" and last_rel >= last_sma:
                exits.append((sym, "mean_reversion_tp"))
            elif pos["side"] == "SHORT" and last_rel <= last_sma:
                exits.append((sym, "mean_reversion_tp"))
            continue

        # Check new entry candidate
        if last_gap < cfg.p2_min_gap:
            continue
        side = None
        if last_z < -cfg.p2_z_thresh:
            side = "LONG"
        elif last_z > cfg.p2_z_thresh:
            side = "SHORT"
        if side is None:
            continue

        coin_ret = aligned_c.pct_change()
        beta = float((coin_ret.rolling(168).cov(btc_ret) / btc_var).clip(0.5, 2.0).fillna(1.0).iloc[-1])
        atr_val = float(calc_atr(df, 14).iloc[-1])
        last_close = float(df["close"].iloc[-1])
        stop_pct = (cfg.p2_atr_stop * atr_val) / last_close
        if not np.isfinite(stop_pct) or stop_pct <= 0.004 or stop_pct > 0.25:
            continue

        entries.append({
            "symbol": sym,
            "side": side,
            "score": abs(last_z),
            "z": last_z,
            "gap": last_gap,
            "beta": beta,
            "stop_pct": stop_pct,
            "last_close": last_close,
        })

    entries.sort(key=lambda x: x["score"], reverse=True)
    all_z.sort(key=lambda x: abs(x[1]), reverse=True)
    return exits, entries, all_z[:3]


def evaluate_donch_htf(
    klines_1d: dict[str, pd.DataFrame],
    open_positions: dict[str, dict],
    cfg: BotConfig,
) -> tuple[list[tuple[str, str]], list[dict], str]:
    """
    Evaluate 24H Daily Donchian(20/10) + BTC 50D EMA Regime Filter on latest completed daily bar.
    Returns:
      - exits: list of (symbol, reason)
      - entries: ranked list of candidate dicts
      - btc_regime_str: "BULL (BTC > 50D EMA)" or "BEAR (BTC < 50D EMA)"
    """
    btc = klines_1d.get("BTCUSDT")
    if btc is None or len(btc) < cfg.donch_btc_ema_days + 5:
        return [], [], "UNKNOWN"

    btc_ema = btc["close"].ewm(span=cfg.donch_btc_ema_days, adjust=False).mean()
    btc_up = bool(btc["close"].iloc[-1] > btc_ema.iloc[-1])
    btc_regime_str = f"BULL (BTC > {cfg.donch_btc_ema_days}D EMA)" if btc_up else f"BEAR (BTC < {cfg.donch_btc_ema_days}D EMA)"

    exits = []
    entries = []
    min_bars = max(cfg.donch_entry_days, cfg.donch_exit_days, 20) + 2

    for sym, df in klines_1d.items():
        if len(df) < min_bars:
            continue
        c = df["close"]
        h = df["high"]
        l = df["low"]

        last_c = float(c.iloc[-1])
        hh_in = float(h.iloc[-(cfg.donch_entry_days + 1):-1].max())
        ll_in = float(l.iloc[-(cfg.donch_entry_days + 1):-1].min())
        ll_out = float(l.iloc[-(cfg.donch_exit_days + 1):-1].min())
        hh_out = float(h.iloc[-(cfg.donch_exit_days + 1):-1].max())

        # Check Donchian counter-channel exit for open positions
        if sym in open_positions:
            pos = open_positions[sym]
            if pos["side"] == "LONG" and last_c < ll_out:
                exits.append((sym, f"{cfg.donch_exit_days}D_donch_exit"))
            elif pos["side"] == "SHORT" and last_c > hh_out:
                exits.append((sym, f"{cfg.donch_exit_days}D_donch_exit"))
            continue

        # Check fresh breakout aligned with BTC regime
        side = None
        if last_c > hh_in and btc_up:
            side = "LONG"
        elif last_c < ll_in and (not btc_up) and cfg.donch_allow_short:
            side = "SHORT"
        if side is None:
            continue

        atr_val = float(calc_atr(df, 14).iloc[-1])
        stop_dist = cfg.donch_atr_stop * atr_val
        stop_pct = stop_dist / last_c
        if not np.isfinite(stop_pct) or stop_pct <= 0.005 or stop_pct > 0.40:
            continue

        roc = abs(last_c - float(c.iloc[-(cfg.donch_entry_days + 1)])) / float(c.iloc[-(cfg.donch_entry_days + 1)])
        entries.append({
            "symbol": sym,
            "side": side,
            "score": roc,
            "stop_dist": stop_dist,
            "stop_pct": stop_pct,
            "last_close": last_c,
            "btc_regime": btc_regime_str,
        })

    entries.sort(key=lambda x: x["score"], reverse=True)
    return exits, entries, btc_regime_str
