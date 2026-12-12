#!/usr/bin/env bash
# Install the lightweight watchlist2streaming server as a background service.
# Works on any Raspberry Pi, including the Zero / Zero W. Run from the repo:
#   ./deploy/pi/install.sh
set -euo pipefail

APP_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
APP_USER="${SUDO_USER:-$(id -un)}"
DATA_DIR="${W2S_DATA_DIR:-$APP_DIR/data-lite}"
ENV_FILE=/etc/watchlist2streaming.env
UNIT=/etc/systemd/system/watchlist2streaming.service

echo "==> Installing Python and requests from the system packages (no compiling needed)"
sudo apt-get update -qq
sudo apt-get install -y -qq python3 python3-requests

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  echo "Python 3.10 or newer is required (found $(python3 -V)). Use Raspberry Pi OS Bookworm or newer." >&2
  exit 1
fi

echo "==> Data directory: $DATA_DIR"
mkdir -p "$DATA_DIR"

if [ ! -f "$ENV_FILE" ]; then
  echo "==> Creating $ENV_FILE (edit it to set a password or a TMDB key)"
  sudo install -m 600 -o root -g root /dev/null "$ENV_FILE"
  sudo tee "$ENV_FILE" >/dev/null <<'CONF'
# watchlist2streaming settings. After editing run:
#   sudo systemctl restart watchlist2streaming
W2S_PORT=8080
# Password for the web page (recommended if anyone outside your home network can reach it):
#W2S_PASSWORD=
# Free TMDB key, only needed for the TMDB data source:
#TMDB_API_KEY=
# Free films on official YouTube channels (e.g. Netzkino): a YouTube Data API key turns it on:
#YOUTUBE_API_KEY=
# Other channels/playlists than the defaults, comma-separated handles, playlist ids or playlist links:
#W2S_YOUTUBE_CHANNELS=netzkino
# Hour of the nightly refresh (0-23), -1 turns it off:
W2S_REFRESH_HOUR=4
# Parallel lookups. 2 suits a Pi Zero; a Pi 3/4/5 can use 4-6:
W2S_WORKERS=2
CONF
fi

# TMDB key: pass it as TMDB_API_KEY=... ./deploy/pi/install.sh, or type it when asked.
# It is stored only in $ENV_FILE (readable by root), never in the repository.
TMDB_KEY="${TMDB_API_KEY:-}"
if [ -z "$TMDB_KEY" ] && [ -t 0 ] && ! sudo grep -q '^TMDB_API_KEY=.' "$ENV_FILE"; then
  read -r -p "TMDB API key for the TMDB data source (optional, Enter to skip): " TMDB_KEY
fi
if [ -n "$TMDB_KEY" ]; then
  if [[ "$TMDB_KEY" =~ ^[A-Za-z0-9._-]+$ ]]; then
    sudo sed -i '/^#\{0,1\}TMDB_API_KEY=/d' "$ENV_FILE"
    echo "TMDB_API_KEY=$TMDB_KEY" | sudo tee -a "$ENV_FILE" >/dev/null
    echo "==> TMDB key saved in $ENV_FILE"
  else
    echo "That doesn't look like a TMDB key; skipped. Add it to $ENV_FILE later." >&2
  fi
fi

echo "==> Installing the systemd service"
sed -e "s|@USER@|$APP_USER|g" -e "s|@APP_DIR@|$APP_DIR|g" -e "s|@DATA_DIR@|$DATA_DIR|g" \
  "$APP_DIR/deploy/pi/watchlist2streaming.service" | sudo tee "$UNIT" >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now watchlist2streaming
sudo systemctl restart watchlist2streaming

PORT="$(sudo sed -n 's/^W2S_PORT=//p' "$ENV_FILE" | tail -1)"
echo
echo "Done. Open one of these in a browser on your network:"
for ip in $(hostname -I); do
  case "$ip" in *:*) ;; *) echo "  http://$ip:${PORT:-8080}" ;; esac
done
echo "Logs: journalctl -u watchlist2streaming -f"
