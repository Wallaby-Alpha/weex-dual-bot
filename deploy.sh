#!/usr/bin/env bash
# Run this on your DigitalOcean Ubuntu droplet after cloning the repo into /opt/weex_dual_bot
set -euo pipefail

cd /opt/weex_dual_bot

# Ensure Python venv & pip are available
if ! command -v python3 >/dev/null 2>&1; then
  apt-get update && apt-get install -y python3 python3-venv python3-pip
fi

if [ ! -d "venv" ]; then
  python3 -m venv venv
fi

./venv/bin/pip install --upgrade pip
./venv/bin/pip install -r requirements.txt

if [ ! -f ".env" ]; then
  cp .env.example .env
  echo "Created .env from .env.example — edit .env with your Telegram & WEEX keys before starting live."
fi

cp weex-bot.service /etc/systemd/system/weex-bot.service
systemctl daemon-reload
systemctl enable weex-bot

echo "Setup complete! Next steps:"
echo "  1. nano /opt/weex_dual_bot/.env"
echo "  2. ./venv/bin/python bot.py --test-telegram"
echo "  3. ./venv/bin/python bot.py --once"
echo "  4. systemctl restart weex-bot && journalctl -u weex-bot -f"
