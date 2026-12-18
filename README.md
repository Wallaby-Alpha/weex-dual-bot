# WEEX Dual-Engine Trading Bot (`P2-LTF` + `DONCH-HTF`)

Runs two uncorrelated, mechanical strategies on WEEX USDT perpetuals from a single DigitalOcean droplet:

1. **⚡ `[P2-LTF | 1H Mean-Rev]`** — 1H Beta-Hedged Relative-to-BTC Mean Reversion (`Z > 3.25`, `Gap ≥ 2.0%`, rolling 7-day beta BTC hedge, `3× ATR` spread stop, `18h` time stop, max 4 pairs).
2. **🏔️ `[DONCH-HTF | 24H Trend]`** — 24H Daily Donchian(`20/10`) Breakout with `3× ATR` hard stop and BTC `50D EMA` regime filter (max 6 positions).

---

## 1. Set Up Telegram Alerts (2 minutes)
1. Open Telegram and message **`@BotFather`** → send `/newbot` → copy the **Bot Token**.
2. Open a chat with your new bot and send `/start`.
3. Visit `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` in your browser and copy the `"chat":{"id": ...}` number.
4. Put both values into `.env` as `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
5. Test how `[P2-LTF]` and `[DONCH-HTF]` alerts look on your phone:
   ```bash
   python bot.py --test-telegram
   ```

---

## 2. Deploy on a DigitalOcean Droplet (Ubuntu 22.04 / 24.04)

A basic \$6/mo Droplet (1 vCPU, 1 GB RAM) is plenty.

```bash
# 1. SSH into your droplet and create the directory
mkdir -p /opt/weex_dual_bot
# (Upload all files from this folder via scp or git clone into /opt/weex_dual_bot)

# 2. Create Python virtualenv and install dependencies
cd /opt/weex_dual_bot
python3 -m venv venv
./venv/bin/pip install -r requirements.txt

# 3. Configure .env (start with DRY_RUN=true!)
cp .env.example .env
nano .env

# 4. Run a single verification cycle against live WEEX market data
./venv/bin/python bot.py --once

# 5. Install and start as a persistent systemd service
cp weex-bot.service /etc/systemd/system/weex-bot.service
systemctl daemon-reload
systemctl enable --now weex-bot

# 6. Watch live logs
journalctl -u weex-bot -f
```

---

## 3. Going From Paper (`DRY_RUN=true`) to De Minimis Live
1. Let the bot run in `DRY_RUN=true` for 2–3 days and confirm Telegram alerts + `state/trades.csv` look clean.
2. In WEEX, create a Futures API key with **Trade** permission enabled (disable Withdrawal!) and whitelist your DigitalOcean droplet's IP address.
3. Put `WEEX_API_KEY`, `WEEX_SECRET_KEY`, and `WEEX_PASSPHRASE` into `.env`, verify `P2_RISK_USD=5.0` / `DONCH_RISK_USD=10.0`, set `DRY_RUN=false`, and restart:
   ```bash
   systemctl restart weex-bot
   ```
